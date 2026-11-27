"""Run the inventory eviction trial in a new, dedicated two-node minikube profile."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import time
import uuid

import durability

parser = argparse.ArgumentParser()
for arg in ('profile', 'kubeconfig', 'bundle', 'probe', 'storage', 'output', 'baseline-id', 'journal-id'):
    parser.add_argument('--'+arg, required=True)
args = parser.parse_args()
p = args.profile
if not p.startswith('sdi-ivmove-'):
    raise SystemExit('requires a dedicated sdi-ivmove- profile')
ns = 'sdi-patrol'
out = Path(args.output)
out.mkdir(parents=True, exist_ok=False)
K = ['kubectl', '--kubeconfig', args.kubeconfig, '--context', p, '--request-timeout=12s']
N = ['-n', ns]
def run(cmd, data=None):
    r = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=135)
    if r.returncode:
        raise RuntimeError(str(cmd[:3])+' '+r.stderr[-900:]+' '+r.stdout[-200:])
    return r.stdout
def k(*a, data=None):
    return run(K+list(a),data)
def get(*a):
    return json.loads(k(*a,'-o','json'))
def save(name, value):
    (out/(name+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def create(obj):
    k('create','-f','-',data=json.dumps(obj))
def wait(test, limit=65):
    until=time.monotonic()+limit
    while time.monotonic()<until:
        value=test()
        if value:
            return value
        time.sleep(.25)
    raise RuntimeError(f'timed out waiting for {test}')
def ready(obj):
    return any(x['type']=='Ready' and x['status']=='True' for x in obj['status'].get('conditions', []))
def pod_info(label,node):
    items=get(*N,'get','pods','-l','app='+label)['items']
    for pod in items:
        meta=pod['metadata']
        if not meta.get('deletionTimestamp') and pod['spec'].get('nodeName')==node and ready(pod):
            return dict(name=meta['name'],uid=meta['uid'],node=node,ready=True,
                        podIP=pod['status']['podIP'],imageID=pod['status']['containerStatuses'][0]['imageID'])
def snapshot(node):
    return dict(inventory=wait(lambda:pod_info('inventory-reader',node)),
                clearance=wait(lambda:pod_info('clearance-monitor',p)),
                serviceIP=get(*N,'get','svc','inventory-reader')['spec']['clusterIP'],
                inventoryGeneration=get(*N,'get','deployment','inventory-reader')['metadata']['generation'])
def endpoints(uid):
    items=get(*N,'get','endpointslices','-l','kubernetes.io/service-name=inventory-reader')
    ids={ep['targetRef']['uid'] for item in items['items'] for ep in item['endpoints']
         if ep.get('conditions',{}).get('ready') is True}
    return items if ids=={uid} else None
def probecall(mode,*arguments):
    return json.loads(k(*N,'exec','stationary-probe','--','python','/tmp/probe.py',mode,trial_id,*arguments))
def journal_available():
    try:
        return probecall('journal')['status'] == 200
    except RuntimeError:
        # The Service DNS and HTTP port may still be starting. This probe is read-only.
        return False

def sample_gate(role,name,after):
    for line in (out/'stream.jsonl').read_text().splitlines():
        try:
            row=json.loads(line)
        except ValueError:
            continue
        if row['role']==role and row['correct'] and row['pod']==name and row['start_epoch']>=after:
            return True
    return False

trial_id='move-'+uuid.uuid4().hex
b=Path(args.bundle)
bundle=json.loads(b.read_text())
resources=[e['manifest'] for e in bundle['workloadManifests']]
assert [obj['metadata']['namespace'] for obj in resources]==[ns]*4
assert {obj['metadata']['name'] for obj in resources}=={'clearance-monitor','inventory-reader'}
node_b=p+'-m02'
nodes=get('get','nodes')['items']
assert {n['metadata']['name'] for n in nodes}=={p,node_b}
k('--request-timeout=125s','wait','--for=condition=Ready','nodes','--all','--timeout=120s')
assert ns not in [o['metadata']['name'] for o in get('get','ns')['items']]
images={m['spec']['template']['spec']['containers'][0]['image'] for m in resources if m['kind']=='Deployment'}
baseline='sdi-patrol:20261127-1'
durable_image='sdi-patrol:20261127-journal1'
expected_images = {baseline: args.baseline_id, durable_image: args.journal_id}
assert images == set(expected_images)
node_images={}
for node in (p,node_b):
    entries=json.loads(run(['docker','exec',node,'crictl','images','-o','json']))['images']
    node_images[node]={}
    for tag in sorted(images):
        image_id=next(i['id'] for i in entries if any(s.endswith('/'+tag) for s in i['repoTags']))
        assert image_id == expected_images[tag], f'{node}: unexpected image for {tag}'
        node_images[node][tag]=image_id
policies=bundle['maleBindings']
assert {a['targetRef']['manifestId']:a['placement'] for a in policies}=={'deployment.clearance-monitor':'deviceLocked','deployment.inventory-reader':'flexible'}
save('setup',dict(profile=p,bundleId=bundle['bundleId'],bundleSha256=hashlib.sha256(b.read_bytes()).hexdigest(),
    nodeImages=node_images,nodes=[n['metadata']['name'] for n in nodes],sourcePolicy=policies,
    placementMethod='plain Kubernetes; map clearance target to the test node via nodeSelector, leave inventory unchanged',
    kubernetes=get('version'),apiGroups=[x['name'] for x in json.loads(k('get','--raw','/apis'))['groups']]))
create({'apiVersion':'v1','kind':'Namespace','metadata':{'name':ns}})
k('label','node',p,'sdi-test-journal=primary')
k('apply','-f',args.storage)
k(*N,'--request-timeout=125s','rollout','status','deployment/inventory-journal','--timeout=120s')
def storage_snapshot():
    claim=get(*N,'get','pvc','inventory-journal-data')
    assert claim['status']['phase']=='Bound'
    volume=get('get','pv',claim['spec']['volumeName'])
    backend=wait(lambda:pod_info('inventory-journal',p))
    backend_spec=get(*N,'get','pod',backend['name'])['spec']
    owner=next(c for c in backend_spec['containers'] if c['name']=='journal')
    mount=next(m for m in owner['volumeMounts'] if m['name']=='journal-data')
    source=next(v for v in backend_spec['volumes'] if v['name']==mount['name'])
    db_path=next(e['value'] for e in owner['env'] if e['name']=='PATROL_DB_PATH')
    assert source['persistentVolumeClaim']['claimName']==claim['metadata']['name']
    assert Path(mount['mountPath']) in Path(db_path).parents
    assert volume['spec']['claimRef']['uid']==claim['metadata']['uid']
    k(*N,'exec',backend['name'],'-c','journal','--','test','-f',db_path)
    return dict(pod=backend,claimName=claim['metadata']['name'],dbPath=db_path,mountPath=mount['mountPath'],
                claim=claim['metadata']['uid'],volume=volume['metadata']['uid'],
                volumeName=volume['metadata']['name'],storageClass=claim['spec']['storageClassName'],
                serviceIP=get(*N,'get','svc','inventory-journal')['spec']['clusterIP'])
storage_before=storage_snapshot()
save('storage-before',storage_before)
k('cordon',node_b)
for obj in resources:
    if obj['kind']=='Deployment' and obj['metadata']['name']=='clearance-monitor':
        obj['spec']['template']['spec']['nodeSelector']={'kubernetes.io/hostname':p}
    create(obj)
create({'apiVersion':'v1','kind':'Pod','metadata':{'name':'stationary-probe','namespace':ns},
        'spec':{'nodeSelector':{'kubernetes.io/hostname':p},'containers':[{'name':'probe','image':baseline,
        'imagePullPolicy':'Never','command':['sleep','1200']}]}})
k(*N,'--request-timeout=125s','wait','--for=condition=Ready','pod/stationary-probe','--timeout=120s')
k(*N,'exec','-i','stationary-probe','--','sh','-c','cat > /tmp/probe.py',data=Path(args.probe).read_text())
before=snapshot(p)
save('before',before)
save('endpoints-before',wait(lambda:endpoints(before['inventory']['uid'])))
k('uncordon',node_b)
wait(journal_available)
durability.before_move(probecall,trial_id,before['inventory'],out)
print('before',before,flush=True)
with (out/'stream.jsonl').open('w') as stdout,(out/'stream.err').open('w') as stderr:
    proc=subprocess.Popen(K[:-1]+N+['exec','stationary-probe','--','sh','-c',
        'echo $$ > /tmp/stream.pid; exec python -u /tmp/probe.py stream "$1"','sh',trial_id],stdout=stdout,stderr=stderr)
    try:
        wait(lambda:sample_gate('clearance',before['clearance']['name'],0) and sample_gate('inventory',before['inventory']['name'],0))
        time.sleep(2.0)
        k('cordon',p)
        eviction={'apiVersion':'policy/v1','kind':'Eviction','metadata':{'namespace':ns,'name':before['inventory']['name']},
                  'deleteOptions':{'preconditions':{'uid':before['inventory']['uid']}}}
        start=time.time()
        ack=k('create','--raw',f"/api/v1/namespaces/{ns}/pods/{before['inventory']['name']}/eviction",'-f','-',data=json.dumps(eviction))
        ack_at=time.time()
        save('eviction',{'request':eviction,'response':json.loads(ack)})
        after=snapshot(node_b)
        save('after',after)
        save('endpoints-after',wait(lambda:endpoints(after['inventory']['uid'])))
        wait(lambda:sample_gate('inventory',after['inventory']['name'],start))
        ready_at=time.time()
        durability.after_move(probecall,trial_id,after['inventory'],out)
        storage_after=storage_snapshot()
        save('storage-after',storage_after)
        assert storage_after==storage_before, 'unexpected change in journal Pod, volume or service'
        save('operations',dict(runId=trial_id,evictionStart=start,evictionAck=ack_at,postReadyEnd=ready_at,
             probePod=get(*N,'get','pod','stationary-probe')['metadata']['uid']))
        time.sleep(2.0)
        wait(lambda:sample_gate('inventory',after['inventory']['name'],ready_at) and sample_gate('clearance',after['clearance']['name'],ready_at))
        print('after',after,flush=True)
    finally:
        k(*N,'exec','stationary-probe','--','sh','-c','if test -r /tmp/stream.pid; then kill -TERM "$(cat /tmp/stream.pid)"; fi')
        proc.wait(timeout=10)
assert proc.returncode==0,proc.returncode
