#!/usr/bin/env python3
# Offline test of apps/crossplane-api/composition.yaml: renders the go-template (same text/template + sprig engine as function-go-templating)
# for demo1-like XRs and compares it with BASE_REF's composition (default origin/main). No cluster needed.
#   cd hack/composition-test && go build -o render . && python3 -I harness.py
# Needs: go, python3 + pyyaml, git. Covers the VM and Talos layers (verify/platform need more observed state). See README in the PR for scenarios.
import yaml, json, subprocess, copy, sys
import os, tempfile
HERE=os.path.dirname(os.path.abspath(__file__)); ROOT=os.path.abspath(os.path.join(HERE,'..','..'))
S=tempfile.mkdtemp(prefix='comptest-')   # scratch dir for rendered templates and inputs
BASE=os.environ.get('BASE_REF','origin/main')   # composition to compare against
def tmpl(path):
    d=list(yaml.safe_load_all(open(path)))[0]
    return [s for s in d['spec']['pipeline'] if 'input' in s and 'inline' in s.get('input',{})][0]['input']['inline']['template']
open(S+'/comp-old.yaml','w').write(subprocess.check_output(['git','-C',ROOT,'show',BASE+':apps/crossplane-api/composition.yaml'],text=True))
open(S+'/old.tmpl','w').write(tmpl(S+'/comp-old.yaml'))
open(S+'/new.tmpl','w').write(tmpl(ROOT+'/apps/crossplane-api/composition.yaml'))
env=list(yaml.safe_load_all(open(ROOT+'/apps/crossplane-environment/environmentconfig.yaml')))[0]['data']
def xr(version='v1.14.5', status=None, annotations=None):
    x={'apiVersion':'platform.ellin.net/v1alpha1','kind':'TalosCluster',
       'metadata':{'name':'demo1','namespace':'default','annotations':annotations or {}},
       'spec':{'proxmoxRef':'homelab','talosVersion':version,'kubernetesVersion':'v1.37.1','storage':'truenas-fast-storage',
               'network':{'controlPlaneIP':'192.168.10.57','workerIPs':[]},'controlPlane':{},'workers':{'count':0}}}
    if status: x['status']=status
    return x
def done(): return {'resource':{'status':{'atProvider':{'manifest':{'status':{'succeeded':1}}}}}}
def render(which, x, vms_ready=True):
    obs={('vm-demo1-cp-1-r3' if which=='old' else 'vm-demo1-cp-1-r5'):done()} if vms_ready else {}
    inp={'observed':{'composite':{'resource':x},'resources':obs},'context':{'apiextensions.crossplane.io/environment':env}}
    open(S+'/in.json','w').write(json.dumps(inp))
    p=subprocess.run([HERE+'/render',S+f'/{which}.tmpl',S+'/in.json'],capture_output=True,text=True)
    if p.returncode: return None,p.stderr.strip()
    docs=[d for d in yaml.safe_load_all(p.stdout) if d]
    return docs,None
def jobs(docs):
    out={}
    for d in docs:
        if d.get('kind')=='Object':
            n=d['metadata']['annotations']['gotemplating.fn.crossplane.io/composition-resource-name']
            out[n]=d['spec']['forProvider']['manifest']
    return out
def status(docs): return next(d for d in docs if d.get('kind')=='TalosCluster' and 'status' in d)['status']
def check(name, cond, extra=''): print(('PASS ' if cond else 'FAIL ')+name+(' '+extra if extra else ''))

# A: old vs new on demo1 as it is today (v1.14.5, no status)
o,e=render('old',xr()); n,e2=render('new',xr()); assert o and n,(e,e2)
jo,jn=jobs(o),jobs(n)
print('resources:',sorted(jn))
def norm(js):   # map r4 -> r3 and drop CLONE_TYPE (the two intended changes of the clone-type PR)
    out={}
    for k,v in js.items():
        v=json.loads(json.dumps(v).replace('-r4','-r3'))
        for c in v.get('spec',{}).get('template',{}).get('spec',{}).get('containers',[]):
            c['env']=[e for e in c.get('env',[]) if e['name']!='CLONE_TYPE']
        out[k.replace('-r4','-r3')]=v
    return out
check('A  same resource set old/new (modulo r3->r4)', sorted(jo)==sorted(norm(jn)))
check('A  all Objects identical old/new, except the r4 names and CLONE_TYPE', jo==norm(jn))
check('A  new status records createdTalosVersion v1.14.5', status(n).get('createdTalosVersion')=='v1.14.5', str(status(n).get('createdTalosVersion')))
# B: spec bumped to 1.14.6 but status holds the creation version -> VM/Talos Jobs unchanged
b,e=render('new',xr('v1.14.6',{'createdTalosVersion':'v1.14.5'})); assert b,e
jb=jobs(b)
check('B  bumped spec, status=v1.14.5: all Objects identical to A', jb==jn)
check('B  status stays v1.14.5', status(b)['createdTalosVersion']=='v1.14.5')
# B2: what the OLD composition would do on the same bump (the problem)
ob,e=render('old',xr('v1.14.6')); job=jobs(ob)
diff=[k for k in jo if jo[k]!=job.get(k)]
check('B2 OLD composition + bump changes Jobs (confirms the problem)', len(diff)>0, str(diff))
# C: brand-new cluster at v1.14.6 uses template 9101
c,e=render('new',xr('v1.14.6'),vms_ready=False); jc=jobs(c)
vm=jc['vm-demo1-cp-1-r5']['spec']['template']['spec']['containers'][0]['env']
tid=[x['value'] for x in vm if x['name']=='TEMPLATE_ID'][0]
check('C  new v1.14.6 cluster clones template 9101', tid=='9101', tid)
check('C  status createdTalosVersion v1.14.6', status(c)['createdTalosVersion']=='v1.14.6')
# A2: template used for the unchanged case
vm=jn['vm-demo1-cp-1-r5']['spec']['template']['spec']['containers'][0]['env']
tid=[x['value'] for x in vm if x['name']=='TEMPLATE_ID'][0]
check('A  v1.14.5 cluster clones template 9100', tid=='9100', tid)
# D: missing template -> clear failure
d,e=render('new',xr('v1.14.7'),vms_ready=False)
check('D  missing template fails with a clear message', d is None and 'no Proxmox template' in (e or ''), (e or '')[:140])
# E: teardown of a cluster whose template is missing must still render
t,e=render('new',xr('v1.14.7',annotations={'platform.ellin.net/teardown':'true'}),vms_ready=False)
check('E  teardown not blocked by a missing template', t is not None and any('teardown-demo1' in k for k in jobs(t)), e or '')

# ---- F2 upgrade layer ----
def obs_built(extra=None):
    o={k:done() for k in ['vm-demo1-cp-1-r5','talos-demo1-r5','verify-demo1-r5','platform-demo1-p3']}
    o.update(extra or {}); return o
def render_obs(which, x, obs):
    inp={'observed':{'composite':{'resource':x},'resources':obs},'context':{'apiextensions.crossplane.io/environment':env}}
    open(S+'/in.json','w').write(json.dumps(inp))
    p=subprocess.run([HERE+'/render',S+f'/{which}.tmpl',S+'/in.json'],capture_output=True,text=True)
    return (None,p.stderr) if p.returncode else ([d for d in yaml.safe_load_all(p.stdout) if d],None)
def cond(docs,t): return next(c for d in docs if d.get('kind')=='ClaimConditions' for c in d['conditions'] if c['type']==t)
UP='upgrade-demo1-v1-14-6'
base_status={'createdTalosVersion':'v1.14.5','talosVersion':'v1.14.5'}
# U1: nothing to upgrade
u,e=render_obs('new',xr('v1.14.5',base_status),obs_built()); ju=jobs(u)
check('U1 same version: no upgrade Object, phase Ready', not any(k.startswith('upgrade-') for k in ju) and status(u)['phase']=='Ready')
check('U1 Upgrading condition False', cond(u,'Upgrading')['status']=='False')
# U2: bump -> upgrade Job
u2,e=render_obs('new',xr('v1.14.6',base_status),obs_built()); j2=jobs(u2)
check('U2 bump: upgrade Object rendered', UP in j2, str(sorted(j2)))
env2={x['name']:x['value'] for x in j2[UP]['spec']['template']['spec']['containers'][0]['env']}
check('U2 Job env', env2.get('TARGET_VERSION')=='v1.14.6' and env2.get('CP_IP')=='192.168.10.57' and len(env2.get('SCHEMATIC',''))==64 and env2.get('WORKER_IPS')=='', str(env2))
check('U2 phase Upgrading, condition True/InProgress', status(u2)['phase']=='Upgrading' and cond(u2,'Upgrading')['status']=='True' and cond(u2,'Upgrading')['reason']=='InProgress')
check('U2 status.talosVersion still v1.14.5, created unchanged', status(u2)['talosVersion']=='v1.14.5' and status(u2)['createdTalosVersion']=='v1.14.5')
same=all(j2[k]==ju[k] for k in ju if not k.startswith('upgrade-'))
check('U2 VM/Talos/verify/platform Objects identical to U1 (bump does not touch them)', same)
check('U2 Job mounts the script ConfigMap and both secrets', [v.get('configMap',{}).get('name') or v.get('secret',{}).get('secretName') for v in j2[UP]['spec']['template']['spec']['volumes']]==['upgrade-cluster','demo1-kubeconfig','demo1-talosconfig'])
# U3: succeeded -> status.talosVersion = target, Ready
u3,e=render_obs('new',xr('v1.14.6',base_status),obs_built({UP:done()}))
check('U3 succeeded: status.talosVersion v1.14.6, phase Ready, Object still rendered once', status(u3)['talosVersion']=='v1.14.6' and status(u3)['phase']=='Ready' and UP in jobs(u3))
# U4: next reconcile, status holds the target -> Object no longer rendered
u4,e=render_obs('new',xr('v1.14.6',{'createdTalosVersion':'v1.14.5','talosVersion':'v1.14.6'}),obs_built({UP:done()}))
check('U4 settled: upgrade Object dropped, status stays v1.14.6', UP not in jobs(u4) and status(u4)['talosVersion']=='v1.14.6' and status(u4)['phase']=='Ready')
# U5/U7: platform not finished
partial={k:done() for k in ['vm-demo1-cp-1-r5','talos-demo1-r5']}
u5,e=render_obs('new',xr('v1.14.6',base_status),partial)
check('U5 bump while the cluster is still being built: no upgrade yet', UP not in jobs(u5))
u7,e=render_obs('new',xr('v1.14.6',base_status),{**partial,UP:{}} | {UP:{'resource':{'status':{}}}})
check('U7 running upgrade survives platformDone blip', UP in jobs(u7))
# U6: failed
u6,e=render_obs('new',xr('v1.14.6',base_status),obs_built({UP:{'resource':{'status':{'atProvider':{'manifest':{'status':{'failed':1}}}}}}}))
c=cond(u6,'Upgrading'); check('U6 failed: UpgradeFailed with a hint', c['reason']=='UpgradeFailed' and 'delete that Job' in c.get('message',''))
# U8: cluster with workers gets the worker IPs
xw=xr('v1.14.6',base_status); xw['spec']['network']['workerIPs']=['192.168.10.58','192.168.10.59']; xw['spec']['workers']={'count':2}
ow=obs_built({k:done() for k in ['vm-demo1-w-1-r5','vm-demo1-w-2-r5']})
u8,e=render_obs('new',xw,ow); j8=jobs(u8)
check('U8 workers: WORKER_IPS passed', UP in j8 and {x['name']:x['value'] for x in j8[UP]['spec']['template']['spec']['containers'][0]['env']}['WORKER_IPS']=='192.168.10.58,192.168.10.59')
# U9: demo1 case: no status.talosVersion yet (falls back to the creation version)
u9,e=render_obs('new',xr('v1.14.5',{'createdTalosVersion':'v1.14.5'}),obs_built())
check('U9 no status.talosVersion yet: falls back and records it', status(u9)['talosVersion']=='v1.14.5')
# U10: teardown never renders an upgrade
ut,e=render_obs('new',xr('v1.14.6',base_status,annotations={'platform.ellin.net/teardown':'true'}),obs_built())
check('U10 teardown: no upgrade Object', not any(k.startswith('upgrade-') for k in jobs(ut)))

# ---- clone type ----
def clone_env(docs, x_name='vm-demo1-cp-1-r5'):
    return {e['name']:e['value'] for e in jobs(docs)[x_name]['spec']['template']['spec']['containers'][0]['env']}
c1,e=render('new',xr('v1.14.5'),vms_ready=False); ce=clone_env(c1)   # brand-new cluster, EnvironmentConfig default
check('T1 default: CLONE_TYPE linked (EnvironmentConfig vm.cloneType)', ce.get('CLONE_TYPE')=='linked', str(ce.get('CLONE_TYPE')))
xf=xr('v1.14.5'); xf['spec']['cloneType']='full'
f,e=render('new',xf,vms_ready=False); check('T2 spec.cloneType full overrides the default', clone_env(f).get('CLONE_TYPE')=='full', e or '')
env_saved=copy.deepcopy(env); env['vm'].pop('cloneType',None)
g,e=render('new',xr('v1.14.5'),vms_ready=False); check('T3 neither set: falls back to linked', clone_env(g).get('CLONE_TYPE')=='linked', e or '')
env['vm']['cloneType']='full'
h,e=render('new',xr('v1.14.5'),vms_ready=False); check('T4 EnvironmentConfig full is the default', clone_env(h).get('CLONE_TYPE')=='full', e or '')
env.clear(); env.update(env_saved)

# ---- F31 per-role placement ----
def wxr(**kw):   # 1 worker; kw: spec top-level extras, cp=..., w=... role overrides
    x=xr('v1.14.5'); x['spec'].pop('storage',None)
    x['spec']['network']['workerIPs']=['192.168.10.58']; x['spec']['workers']={'count':1,**kw.pop('w',{})}
    x['spec']['controlPlane']=kw.pop('cp',{}); x['spec'].update(kw); return x
def two(x):
    d,e=render('new',x,vms_ready=False)
    if d is None: return None,None,e
    return clone_env(d,'vm-demo1-cp-1-r5'),clone_env(d,'vm-demo1-w-1-r5'),None
cpe,we,e=two(wxr(cp={'storage':'local-lvm'},w={'storage':'truenas-fast-storage'}))
check('P1 mixed storage: cp local-lvm, worker NAS', cpe and cpe['STORAGE']=='local-lvm' and we['STORAGE']=='truenas-fast-storage', e or '')
cpe,we,e=two(wxr(storage='truenas-fast-storage',cp={'storage':'local-lvm'}))
check('P2 role overrides spec.storage; worker inherits it', cpe and cpe['STORAGE']=='local-lvm' and we['STORAGE']=='truenas-fast-storage', e or '')
cpe,we,e=two(wxr(w={'node':'pve2'}))
check('P3 worker on pve2 gets pve2 default storage, bridge and template', cpe and cpe['TARGET_NODE']=='pve' and cpe['STORAGE']=='local-lvm' and cpe['TEMPLATE_ID']=='9100' and we['TARGET_NODE']=='pve2' and we['STORAGE']=='truenas-fast-storage' and we['TEMPLATE_ID']=='9102', str((cpe,we,e)))
cpe,we,e=two(wxr(node='pve2'))
check('P4 spec.node applies to both roles', cpe and cpe['TARGET_NODE']==we['TARGET_NODE']=='pve2', e or '')
cpe,we,e=two(wxr())
check('P5 no per-role fields: both roles identical placement', cpe and all(cpe[k]==we[k] for k in ('TARGET_NODE','STORAGE','TEMPLATE_ID','BRIDGE','CI_STORAGE')), e or '')
_,_,e=two(wxr(w={'node':'nope'}))
check('P6 unknown role node fails clearly', e and 'workers: node nope is not in the EnvironmentConfig' in e, (e or '')[:160])
_,_,e=two(wxr(cp={'node':'pve2'},talosVersion='v1.14.6'))
check('P7 missing template for a role names the role and node', e and 'on node pve2 (controlPlane)' in e, (e or '')[:160])
# Talos Job follows the control plane
d,e=render_obs('new',wxr(cp={'storage':'local-lvm'},w={'storage':'truenas-fast-storage'}),{k:done() for k in ['vm-demo1-cp-1-r5','vm-demo1-w-1-r5']})
te={x['name']:x['value'] for x in jobs(d)['talos-demo1-r5']['spec']['template']['spec']['containers'][0]['env']} if d and 'talos-demo1-r5' in jobs(d) else {}
check('P8 talos Job carries the control plane placement', te.get('STORAGE')=='local-lvm', str(te.get('STORAGE')) + (e or ''))
# P9: regression: clusters without per-role fields render identical Jobs to BASE_REF (no Job revision bump needed)
for label,x in (('cp only',xr('v1.14.5')),('with a worker, spec.storage',(lambda y:(y['spec']['network'].update(workerIPs=['192.168.10.58']),y['spec'].update(workers={'count':1}),y)[2])(xr('v1.14.5')))):
    ob={k:done() for k in ['vm-demo1-cp-1-r5','vm-demo1-w-1-r5']}
    o_,_e=render_obs('old',x,ob); n_,_e2=render_obs('new',x,ob)
    check('P9 '+label+': Objects identical to BASE_REF',bool(o_ and n_) and jobs(o_)==jobs(n_),(_e or _e2 or ''))

# ---- #108 per-worker placement ----
def pxr(n=3, placement=None, **kw):
    x=xr(kw.pop('version','v1.14.5')); x['spec'].pop('storage',None)
    x['spec']['network']['workerIPs']=['192.168.10.%d'%(58+i) for i in range(n)]
    x['spec']['workers']={'count':n,**kw.pop('w',{})}
    if placement is not None: x['spec']['workers']['placement']=placement
    x['spec'].update(kw); return x
def workers(x):
    d,e=render('new',x,vms_ready=False)
    if d is None: return None,e
    return [clone_env(d,'vm-demo1-w-%d-r5'%(i+1)) for i in range(x['spec']['workers']['count'])],''
def where(w): return [(v['TARGET_NODE'],v['STORAGE'],v['TEMPLATE_ID']) for v in w or []]
L=('pve','local-lvm','9100'); N=('pve2','truenas-fast-storage','9102')
w,e=workers(pxr(placement=[{}, {'node':'pve2'}]))
check('W1 only w-2 placed on pve2; {} and missing entries use the default', where(w)==[L,N,L], e or str(where(w)))
w,e=workers(pxr(node='pve2',placement=[{'node':'pve'}]))
check('W2 unplaced workers follow spec.node', where(w)==[L,N,N], e or str(where(w)))
w,e=workers(pxr(n=2,w={'node':'pve2'},placement=[{},{'node':'pve'}]))
check('W3 entry beats workers.node', where(w)==[N,L], e or str(where(w)))
w,e=workers(pxr(n=2,placement=[{'storage':'truenas-fast-storage'}]))
check('W4 storage-only entry keeps the node', where(w)==[('pve','truenas-fast-storage','9100'),L], e or str(where(w)))
w,e=workers(pxr(n=2,storage='local-lvm',placement=[{},{'node':'pve2','storage':'truenas-fast-storage'}]))
check('W5 entry storage beats spec.storage', where(w)==[L,N], e or str(where(w)))
_,e=workers(pxr(n=2,storage='local-lvm',placement=[{},{'node':'pve2'}]))
check('W6 inherited local storage on pve2 fails and names the worker', 'demo1-w-2: storage local-lvm is not shared' in e, e[:200])
_,e=workers(pxr(n=2,placement=[{},{'node':'nope'}]))
check('W7 unknown node names the worker', 'demo1-w-2: node nope is not in the EnvironmentConfig' in e, e[:200])
_,e=workers(pxr(n=2,version='v1.14.6',placement=[{},{'node':'pve2'}]))
check('W8 missing template names the worker', 'on node pve2 (demo1-w-2)' in e, e[:200])
w,e=workers(pxr(n=1,version='v1.14.6',w={'node':'pve2'},placement=[{'node':'pve'}]))
check('W9 role node without a template is fine when every worker is placed elsewhere', where(w)==[('pve','local-lvm','9101')], e or str(where(w)))
a_,e=render('new',pxr(n=2),vms_ready=False); b_,e2=render('new',pxr(n=3,placement=[{},{},{'node':'pve2'}]),vms_ready=False)
check('W10 scale-up with a placed new worker leaves existing Jobs unchanged', bool(a_ and b_) and all(jobs(a_)[k]==jobs(b_)[k] for k in jobs(a_)), e or e2 or '')
