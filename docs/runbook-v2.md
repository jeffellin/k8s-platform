# Runbook v2: do-this-if-you-want-that

Task-oriented, step by step, copy-paste. Each task says **when to use it**, then gives **one path for a plain cluster** and **one path if the cluster runs Longhorn**. The long reference runbook is `docs/talos-cluster-runbook.md`; this one is the short version you follow with your hands. New tasks go in the same shape (see "Adding a task" at the end).

How to read it: find your task, check "Before you start", then follow the path that matches your cluster. Anything marked **Not tested** has not been tried on this setup; go slowly there.

## Conventions used in every task

- `<name>` is the cluster name (for example `longhorn-f1`). Its definition is `apps/talos-clusters/<name>.yaml` (the `TalosCluster`).
- Two kubeconfigs: **the cluster's own** (`_talos/<name>/kubeconfig`) and **the manager's** (`_talos/lab-manager/kubeconfig`, the `lab-manager` cluster that runs Crossplane and the Jobs). Get the cluster's with `hack/get-kubeconfig.sh <name>` or `kctx <name>`. Each command below says which one it uses.
- "Merge" always means: branch, commit, PR, merge to `main`. Nothing here is applied until it is merged.
- "Kick Flux" means ask the manager to fetch `main` now instead of waiting up to 10 minutes (see "Kick Flux" at the end).
- Am I running Longhorn? On the cluster's own kubeconfig: `kubectl get sc` shows `longhorn (default)`, or `kubectl -n longhorn-system get nodes.longhorn.io` lists nodes.

## Task: I want MORE workers (scale up)

**Use when:** the cluster needs more capacity, or you are going from 0 to 1 worker, or (with Longhorn) you want more replicas of your data.

### Before you start

1. Pick free IPs and VM IDs on VLAN 10. Free IPs and the VM ID rule are in `VLAN10-IP-ALLOCATION.md`: VM ID is the last two octets, the fourth zero-padded to 3 digits (`192.168.10.65` is `10065`). Reserve the rows there.
2. The new workers continue the numbering: a cluster with `-w-1` and `-w-2` gets `-w-3` next.

### Steps (every cluster)

1. Edit `apps/talos-clusters/<name>.yaml`. Add the new IPs to `network.workerIPs` **and** raise `workers.count` to match. They must agree.
   ```yaml
   network:
     workerIPs: [192.168.10.64, 192.168.10.65, 192.168.10.66]
   workers: {count: 3}
   ```
   To put a new worker on a particular Proxmox node, add `placement` too. Entry 1 is `-w-1`; use `{}` for workers that keep the default, and do not change the entries of existing workers:
   ```yaml
   workers: {count: 3, placement: [{}, {}, {node: pve2}]}
   ```
2. Merge. Kick Flux (manager).
3. Watch the cluster build the new workers (manager kubeconfig):
   ```bash
   kubectl -n default get taloscluster <name> -w
   ```
   It goes `VMsCreating`, `TalosApplying`, `KubernetesVerifying`, `PlatformApplying`, then `Ready`. About 3 minutes on local storage.
4. Check (cluster's own kubeconfig): `kubectl get nodes` shows the new workers `Ready`.
5. **Going from 0 to 1 worker only:** the control plane is re-tainted by itself, but you must also remove `metallb_ignore_exclude_lb: "true"` from the cluster's `metallb` entry in `clusters.yaml`, run `hack/render.py`, and merge `clusters.yaml` plus `clusters/<name>/`. Skipping it leaves the control plane serving LoadBalancer IPs.

### If the cluster runs Longhorn, also do this

Longhorn picks up the new workers by itself, but **it does not give your existing volumes more replicas**. A volume that was lowered during a scale-down stays lowered; the cluster just has more room.

1. Wait until the new nodes are `Ready` in Longhorn (cluster's own kubeconfig). The first time a node joins it pulls the instance-manager image, which can take a few minutes (about 10 on a slow link):
   ```bash
   kubectl -n longhorn-system get nodes.longhorn.io
   ```
2. See how many replicas each volume has:
   ```bash
   kubectl -n longhorn-system get volumes.longhorn.io -o custom-columns=NAME:.metadata.name,REPLICAS:.spec.numberOfReplicas,ROBUSTNESS:.status.robustness
   ```
3. Raise each volume you want protected to the new replica count. Never more than the number of workers (replicas of one volume cannot share a node):
   ```bash
   for v in $(kubectl -n longhorn-system get volumes.longhorn.io -o name); do
     kubectl -n longhorn-system patch $v --type merge -p '{"spec":{"numberOfReplicas":3}}'
   done
   ```
4. Wait until every volume is `healthy` again (they are `degraded` while the new replicas copy). Seen on `longhorn-f1`: three nearly empty 1 GiB volumes took about 2.5 minutes. Larger volumes take longer.
   ```bash
   kubectl -n longhorn-system get volumes.longhorn.io -o custom-columns=NAME:.metadata.name,ROBUSTNESS:.status.robustness
   ```
5. Check the StorageClass: **new** volumes get its replica count (set by the cluster's `longhorn_replicas` option in `clusters.yaml`), whatever the number of workers. If you now have 3 workers and the option says `"3"`, nothing to do. If it says less, the option is set in the cluster's `longhorn` entry in `clusters.yaml` (`longhorn_replicas`, then `hack/render.py` and merge). **Not tested:** whether changing it updates an existing StorageClass (StorageClass parameters cannot be edited in place, and Longhorn reads its default settings only on first install), so after changing it, check `kubectl get sc longhorn -o yaml` and be ready to recreate the class.

Pods already running are not moved to the new workers; they spread when they are next rescheduled (for example `kubectl rollout restart`).

## Task: I want FEWER workers (scale down)

**Use when:** you are done with the capacity, or you need a VM's resources back. The workers removed are always the **highest numbered** ones (`-w-3` before `-w-2`).

### Before you start

1. Run the read-only check. It shows which pods will move, whether anything would be lost, and the exact edit to make (cluster's own kubeconfig, or it fetches one from the manager):
   ```bash
   hack/scale-down-check.sh <name> <workers-to-keep>
   ```
   Read the verdict at the end:
   - `OK` (with or without warnings): no data is lost, carry on.
   - `DATA AT RISK`: stop. Something would be lost with the node (a node-pinned volume such as local-path, or a pod with no controller). Either move that data first, or accept the loss by adding the annotation `platform.ellin.net/allow-data-loss: "true"` to the XR (remove it afterwards). Without the annotation the Job refuses (exit 3).
2. **Never remove the last worker** (0 workers is not supported). Keep at least 1.
3. **Remove one worker per change** unless you know the volumes are small and local; see the time limit below.

### Steps (every cluster)

1. Let the script make the edit for you, then look at it:
   ```bash
   hack/scale-down-check.sh <name> <workers-to-keep> --edit
   git diff apps/talos-clusters/<name>.yaml
   ```
   It removes the last IPs from `network.workerIPs`, lowers `workers.count` to match, and trims `workers.placement` if the cluster has one.
2. Merge. Kick Flux (manager).
3. Watch (manager kubeconfig). The phase is `ScalingDown`; it ends in `Ready` after the platform re-applies:
   ```bash
   kubectl -n default get taloscluster <name> -w
   ```
4. Read the result (manager kubeconfig). `exit=0` is success:
   ```bash
   kubectl -n talos-automation get cm scaledown-<name>-last -o jsonpath='{.data.result}{"\n"}{.data.log}'
   ```
5. Free the removed workers' IPs and VM IDs in `VLAN10-IP-ALLOCATION.md` (the log prints which).

### If the cluster runs Longhorn

**You do not have to do anything extra.** The scale-down Job handles Longhorn itself, in this order, for each removed worker:

1. Volumes that have more replicas than workers kept are **lowered** to the number kept. This reduces redundancy on purpose, because replicas of one volume cannot share a node. It is logged per volume.
2. The worker's replicas are **evicted** (moved to the workers that stay) and the Job waits until none is left on it and no volume is `degraded`.
3. Then it drains, resets and deletes the node and VM as usual, removes the leftover Longhorn node object, and waits for healthy volumes before the next worker.

What you should check afterwards (cluster's own kubeconfig):
```bash
kubectl get nodes                                             # fewer workers
kubectl -n longhorn-system get nodes.longhorn.io              # the removed worker is gone
kubectl -n longhorn-system get volumes.longhorn.io -o custom-columns=NAME:.metadata.name,REPLICAS:.spec.numberOfReplicas,ROBUSTNESS:.status.robustness
```
Every volume should be `healthy`. The replica count is now the number of workers you kept.

**Verified live on `longhorn-f1` (local-lvm, `pve`):** 3 to 2 and 2 to 1 workers, three small volumes, with pods moving to the remaining node; each Job exited 0 without `allow-data-loss`, volumes ended `healthy`, and the test pods' data logs had no gaps. The 3 to 2 Job took about a minute and a half; the 2 to 1 Job was not timed.

### Warning: the Job has a time limit

The Job is killed after **1 hour in total**. The waits add up (up to 20 minutes for the first volume wait; then per worker up to 20 minutes eviction, 10 minutes drain, 5 minutes reset). Removing 2 or more workers in one change can hit the limit in the worst case.

- **Local disks (`local-lvm`), volumes up to about 20 GB:** one worker per change is comfortable. Not measured at 20 GB; measured only with very small volumes.
- **Not tested on iSCSI-backed disks** (a cluster whose storage is the TrueNAS storage). Replica copies over iSCSI are the likely slow part. Before relying on it, time one eviction on a throwaway cluster, and raise `activeDeadlineSeconds` in `apps/crossplane-api/composition.yaml` if you will remove several workers at once.
- If the Job hits the limit, a worker may be evicted with its VM still there. It is safe to retry: fix the cause, then delete the **Job** (not the Object) and it carries on.

### If it goes wrong

| What you see | What it means | What to do |
|---|---|---|
| Exit 3, "REFUSED" in the log | Data at risk (see "Before you start") | Move the data, or set the `allow-data-loss` annotation |
| Exit 4, condition `ScaleDownBlocked` | The drain is blocked (a PodDisruptionBudget, a stuck pod). The node is cordoned and the VM is untouched | `kubectl get pdb -A`, fix it, delete the Job to retry |
| Exit 5 | `talosctl reset` failed on a node that still answers. VM left alone | Fix the node, delete the Job to retry |
| Exit 6 | **Longhorn** eviction did not finish in time. VM left alone, Longhorn scheduling on that node stays off | `kubectl -n longhorn-system get replicas.longhorn.io,volumes.longhorn.io`; usually not enough room or a worker not `Ready`. Fix it, delete the Job to retry. To abandon: `kubectl -n longhorn-system patch nodes.longhorn.io <worker> --type merge -p '{"spec":{"allowScheduling":true,"evictionRequested":false}}'` |
| Job ends `DeadlineExceeded` | The 1 hour limit | Delete the Job to retry; see the warning above |

To retry, delete the Job on the manager: `kubectl -n talos-automation delete job scaledown-<name>-<rev>` (find the name with `kubectl -n talos-automation get jobs`). Delete the Job, **not** the Object.

### Doing it by hand (without the automation)

Only if the Job is disabled (`LONGHORN=0`). Order matters: lower each volume's `spec.numberOfReplicas` to the workers you keep, wait until `healthy`, then patch the worker's Longhorn node with `{"spec":{"allowScheduling":false,"evictionRequested":true}}`, wait until `kubectl -n longhorn-system get replicas.longhorn.io -o wide` shows nothing on it, and only then merge the scale-down. Afterwards delete a lingering `nodes.longhorn.io <worker>`. The reference runbook has the same steps with more detail.

## Task: I want to upgrade Talos (new template, then a cluster upgrade)
**Use when:** a new Talos version is out (for example `v1.14.8`) and you want new clusters to use it, or you want an existing cluster to run it. Reference: "Upgrade Talos" and "Proxmox templates" in `docs/talos-cluster-runbook.md`.

### Before you start
- Upgrades go **one minor version at a time** and **never down**. The Job refuses anything else (exit 3).
- A single control plane **loses the Kubernetes API for a few minutes** while it reboots.
- No etcd snapshot is taken for you. If the cluster matters, take one first: `talosctl -e <cp> -n <cp> etcd snapshot <file>`.
- Pick free template IDs (never reuse one; a template is never edited): `ssh root@pve 'qm status 9103; qm status 9104'` must say `does not exist`. The runbook's "Proxmox templates" table lists the used IDs.
- Check the image exists for the schematic: `curl -sIL -o /dev/null -w '%{http_code}\n' https://factory.talos.dev/image/<schematic>/<version>/nocloud-amd64.raw.xz` prints `200`.

### Steps (every cluster)
1. **Build the template on `pve`** from this machine (`pi1`); nothing needs cloning onto `pve`. The script runs there through SSH, and the image is downloaded on `pve`. Add `--dry-run` to the end first to see the plan:
   ```bash
   ssh root@pve 'bash -s -- v1.14.8 9103 --storage local-lvm --bridge vmbr1' < hack/build-talos-template.sh
   ```
   It must print `ready on pve`. Every template is owned by `pve` (`templateNode`), so build it there. `--bridge vmbr1` matters: the script's default is `vmbr0`.
2. **Build the NAS template** (for `pve2` and for workers on `truenas-fast-storage`) as a full copy of the one you just built. **Not tested** for this version; compare `qm config 9102` first, because a cloud-init drive cannot live on the NAS storage:
   ```bash
   ssh root@pve 'qm clone 9103 9104 --full --storage truenas-fast-storage --name talos-v1.14.8-truenas-fast && qm template 9104'
   ```
   It takes several minutes (a 64 GiB copy over iSCSI).
3. **Check both**: `ssh root@pve 'qm config 9103; qm config 9104'` shows `template: 1`, and `scsi0` on the storage you meant (9103 on `local-lvm`, 9104 on `truenas-fast-storage`). Otherwise the clone falls back to a full clone.
4. **Register them.** In `apps/crossplane-environment/environmentconfig.yaml` add `v1.14.8: 9103` under `nodes.pve.templates` and `v1.14.8: 9104` under `nodes.pve2.templates`; add the two rows to the "Proxmox templates" table in `docs/talos-cluster-runbook.md`. Optionally change `talos.version` (the default for new clusters). Merge, then Kick Flux.
5. **Upgrade a cluster** (only if you want an existing one on the new version): set `talosVersion: v1.14.8` in `apps/talos-clusters/<name>.yaml`. Merge, Kick Flux. The Job `upgrade-<name>-<version-with-dashes>` upgrades one node at a time, control plane first, and the XR shows `Upgrading`, then `Ready`.
6. **Watch it** (manager kubeconfig): `kubectl get taloscluster <name> -w`, and `kubectl -n talos-automation logs -f job/upgrade-<name>-v1-14-8`.
7. **Check the result** (cluster's own kubeconfig, or `talosctl`): `talosctl -e <cp> -n <node> version` for every node.

Registering the template (steps 1 to 4) does not touch any running cluster. Only step 5 does. Workers added later are cloned from the template of the version the cluster was **created** with, then upgraded by the Job.

### If the cluster runs Longhorn, also do this
Nothing extra for the template. For step 5, upgrade when no volume is rebuilding (all volumes `healthy`): `kubectl -n longhorn-system get volumes.longhorn.io` on the cluster's kubeconfig. The Job waits for pods after each node, but it does not know about Longhorn replicas. **Not tested** with Longhorn.

### If it goes wrong
| You see | It means | Do |
|---|---|---|
| `qm status` says the ID exists | The ID is taken | Pick the next free ID; never reuse one |
| Build prints `ready on` another host | It ran on the wrong node | Delete that VM, run it on `pve` |
| `no Proxmox template ... on node <n>` when rendering | The version has no entry for that node | Add it in the EnvironmentConfig (step 4) |
| Clone Job log says `note: ... falling back to full` | The template's disk is not on the role's storage | Check `scsi0` of the template (step 3) |
| XR `UpgradeFailed`, Job exit 3 | Downgrade, more than one minor, image missing, or etcd unhealthy | Read the Job log, fix, delete the Job (not the Object) to retry |
| Exit 5 | A node did not come back healthy; later nodes are untouched | `talosctl -e <cp> -n <node> health`, fix, delete the Job |

If the automation image's `talosctl` is older than the new minor version, rebuild the image (`TALOS_VERSION` in `image/Dockerfile`).

## Kick Flux

Flux on the manager checks `main` about every 10 minutes. To apply a merged change now (manager kubeconfig):

```bash
export KUBECONFIG=~/homelab/k8s-platform/_talos/lab-manager/kubeconfig
ts=$(date +%s)
kubectl -n flux-system annotate gitrepository flux-system reconcile.fluxcd.io/requestedAt=$ts --overwrite
sleep 8
for k in crossplane crossplane-config crossplane-environment crossplane-providerconfig crossplane-api talos-clusters; do
  kubectl -n flux-system annotate kustomization $k reconcile.fluxcd.io/requestedAt=$(date +%s) --overwrite
  sleep 10
done
kubectl -n flux-system get kustomization
```

Why the loop: these Kustomizations depend on each other in this order, and one that is still on an older commit holds up the next ("dependency ... revision is not up to date"). Kicking them in order clears it. All should be `Ready=True` on the new commit. If a Kustomization stays `False` for more than a minute, read its message with `kubectl -n flux-system get kustomization <name> -o jsonpath='{.status.conditions[0].message}'`.

## Adding a task

Copy this shape for each new task:

```
## Task: I want <the outcome, in plain words>
**Use when:** <one sentence>

### Before you start       (checks, things to reserve, what NOT to do)
### Steps (every cluster)  (numbered, with the exact command or edit)
### If the cluster runs Longhorn, also do this   (only when it differs; or "nothing extra")
### If it goes wrong       (a small table: what you see / what it means / what to do)
```

Rules: say which kubeconfig a command uses, never say "as usual", mark anything untested as **Not tested**, and link the reference runbook rather than copying its long explanations.
