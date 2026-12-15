# Runbook: Crossplane-built Talos clusters

Create, update and delete a Crossplane-built Talos cluster (sections 1-3), and onboard any other cluster by the SOPS path (section 4), with what exists today (as of 2026-11-09: backlog epics A-E, F3, F4 done).
Design background: `docs/crossplane-cluster-lifecycle.md` (D15 and section 8.1 for teardown). Open work: the GitHub issues (label `post-mvp`); history and decisions: `docs/design-decisions.md`.

## How it fits together

```
 you ── PR ──▶ main ──▶ Flux on lab-manager ──▶ TalosCluster XR ──▶ composition ──▶ Jobs ──▶ Proxmox VMs
                          (app talos-clusters)    (default ns)       (Crossplane)    (talos-automation ns)
                                                                                          │
                       clusters.yaml + clusters/<name>/  ◀── the new cluster's own Flux syncs this ◀┘
```

- **One cluster = three things in Git** (all written by `hack/new-talos-cluster.sh`):
  1. `apps/talos-clusters/<name>.yaml`: the `TalosCluster` XR (IPs, worker count). Flux on `lab-manager` applies it.
  2. an entry in `clusters.yaml`: the cluster's app list, MetalLB range, hello host.
  3. `clusters/<name>/`: rendered from (2) by `hack/render.py`; the new cluster's Flux syncs it.
- **The XR drives layers in order**, each a Job in namespace `talos-automation` on `lab-manager`:
  `VMsCreating` (clone Jobs) -> `TalosApplying` -> `KubernetesVerifying` -> `PlatformApplying` -> `Ready`.
  Conditions: `VMsReady`, `TalosReady`, `KubernetesReady`, `PlatformReady`. Typical total: about 8 minutes.
- **Things that exist only on the manager** (not in Git): Secrets `proxmox-token` and `aws-credentials` in `talos-automation`, and per cluster
  `<name>-talos-secrets`, `<name>-talosconfig`, `<name>-kubeconfig`, `<name>-age-key`. **Losing the manager loses these** (backups are backlog F6).

Setup used in every command below:

```bash
export KUBECONFIG=~/homelab/k8s-platform/_talos/lab-manager/kubeconfig   # the manager
# Git work: a small change goes as its own branch off main (in a worktree such as ~/homelab/k8s-platform-main); bigger work happens on the plan branch and is merged to main with a PR (merge commit):
cd ~/homelab/k8s-platform-main && git fetch && git checkout -b <branch> origin/main
# Pushing needs the SSH key in an agent in the same shell:
op read "op://HomeLab/Github/private key?ssh-format=openssh" | ssh-add -
```

Nudge Flux after a merge instead of waiting (it polls Git every 1 minute; app Kustomizations reconcile every 10 minutes on their own):

```bash
kubectl -n flux-system annotate gitrepository flux-system reconcile.fluxcd.io/requestedAt="$(date +%s)" --overwrite
```

---

## 1. Create a cluster

**Prerequisites (one-time, already true today):** Proxmox template 9100 on `pve`; Secrets `proxmox-token` and `aws-credentials` on the manager;
image `ellinj/talos-automation:dev`; `VLAN10-IP-ALLOCATION.md` in `~/homelab/terraform/`.

1. **Preview.** Pick a lowercase name (max 32 chars, letters/digits/hyphens). From the worktree:
   ```bash
   hack/new-talos-cluster.sh myapp --workers 2 --dry-run
   ```
   It auto-picks the lowest free control plane IP, worker IPs and a 10-address MetalLB block (judged from the allocation doc's **table rows**, the DHCP range,
   `clusters.yaml` and existing XRs) and prints the allocation rows. Overrides: `--cp-ip`, `--worker-ips a,b`, `--lb-range A-B`, `--hello-host`, `--alloc-doc PATH`.
   Placement: `--node pve2` puts the VMs on another Proxmox node (it must exist in the EnvironmentConfig with a template, or the script stops), and `--storage <id>` picks the Proxmox storage for the VM disks; both are written into the XR `spec` and omitted when not given (defaults come from the EnvironmentConfig). Per role: `--cp-node`, `--cp-storage`, `--worker-node`, `--worker-storage` write `spec.controlPlane.{node,storage}` and `spec.workers.{node,storage}` (see "Placement per role" below). **IPs:** the script takes free IPs from ip-manager (`https://ip.ellin.net`, network `vlan10`) and reserves the cluster's VM and MetalLB rows there when it writes (nothing is reserved on `--dry-run`); `--remove` deletes them again. Opt out with `--no-reserve`, `--no-release` or `--no-ipam`. `IP-ALLOCATION.md` and `VLAN10-IP-ALLOCATION.md` are no longer maintained. A new storage also needs the Proxmox token ACL (see "Choosing the datastore per cluster").
   Rules it enforces: IPs outside the DHCP range `192.168.8.16-192.168.10.50`; VM ID = last two octets (`192.168.10.59` -> `10059`); not `lab-manager`/`talos-test`.
2. **Write it.** Run again without `--dry-run`; add `--write-alloc` to insert the PENDING rows into the allocation doc (otherwise copy the printed rows by hand).
   It writes the XR, the `clusters.yaml` entry, `clusters/<name>/`, and updates `apps/talos-clusters/kustomization.yaml`.
   With `--workers 0` it sets `metallb_ignore_exclude_lb: "true"` (single node: the control plane must serve LoadBalancer IPs).
3. **Review and PR.** `git diff`, commit, push, `gh pr create`, merge. **Merging is the "create" button**: Flux applies the XR and the build starts.
   (`clusters/<name>/` must be on `main` before the platform step, which happens minutes later; this is why they travel in the same PR.)
4. **Commit the allocation doc.** `~/homelab/terraform/VLAN10-IP-ALLOCATION.md` is a separate repo; commit the PENDING rows there (set UP once built).
5. **Watch it build.**
   ```bash
   kubectl get talosclusters -w                       # PHASE column
   kubectl get taloscluster <name> -o jsonpath='{range .status.conditions[*]}{.type}={.status} {.reason}{"\n"}{end}'
   kubectl -n talos-automation get jobs | grep <name>
   kubectl -n talos-automation logs -f job/talos-<name>-r3      # also clone-<name>-cp-1-r3, verify-..., platform-...
   ```
6. **Use it.**
   ```bash
   hack/get-kubeconfig.sh <name> --talosconfig          # writes _talos/<name>/kubeconfig and talosconfig (git-ignored, mode 0600); from a checkout of main
   export KUBECONFIG=$PWD/_talos/<name>/kubeconfig
   kubectl get nodes
   kubectl -n flux-system get kustomization             # all Ready (9 apps)
   curl --resolve hello-<name>.ellin.net:443:<first-LB-IP> https://hello-<name>.ellin.net   # expect 200, Let's Encrypt cert
   ```
   `-o FILE` picks another path; the script reads the Secrets `<name>-kubeconfig` / `<name>-talosconfig` from the manager (default manager kubeconfig:
   `~/homelab/k8s-platform/_talos/lab-manager/kubeconfig`, or `--manager-kubeconfig` / `MANAGER_KUBECONFIG`).
   Expected: control plane tainted `NoSchedule` and worker untainted when `workers > 0`; none tainted at 0 workers; MetalLB `ignoreExcludeLB` false/true accordingly.

**Notes**
- The Pi's DNS resolver caches "not found" for new names; the Route53 record is created by external-dns on the new cluster. Test with `--resolve` or `dig @1.1.1.1`.
- Certificates take 2-5 minutes after Flux is up (DNS-01 via Route53).
- GitHub release downloads (Flux Operator) were flaky once; the platform Job retries. If a Job is `Failed`, read its logs, then see Troubleshooting.

### Proxmox templates

Name: `talos-<version>-<storage>`; the EnvironmentConfig (`apps/crossplane-environment/environmentconfig.yaml`) maps node and Talos version to the VM ID. The name is only a label (nothing reads it); the ID is what counts.

| ID | Name | Talos | Owner node | System disk on | Used for |
|---|---|---|---|---|---|
| 9100 | `talos-v1.14.5-local-lvm` | v1.14.5 | `pve` | `local-lvm` | `pve` clusters on local-lvm |
| 9101 | `talos-v1.14.6-local-lvm` | v1.14.6 | `pve` | `local-lvm` | `pve` clusters on local-lvm |
| 9102 | `talos-v1.14.5-truenas-fast` | v1.14.5 | `pve` | `truenas-fast-storage` (shared) | clusters on the NAS, on any node (`--target`); linked clones |
| 9103 | `talos-v1.14.8` | v1.14.8 | `pve` | `local-lvm` | `pve` clusters on local-lvm |
| 9104 | `talos-v1.14.8-truenas-fast` | v1.14.8 | `pve` | `truenas-fast-storage` (shared) | clusters on the NAS, on any node; full clone of 9103 |

Keep a template while any VM cloned from it exists (linked clones, see "Linked or full clone" in the Creating section). A new Talos version needs a new template on each storage you want linked clones on; otherwise the clone Job falls back to a full copy. Update this table when you add or remove one.

## 2. Update a cluster

What you can change today, and how:

| Change | How | Notes |
|---|---|---|
| **Add workers** (N -> N+k, including 0 -> 1) | Edit `apps/talos-clusters/<name>.yaml`: add IPs to `network.workerIPs` **and** raise `workers.count` (they must match). Reserve the IPs in the allocation doc. PR, merge. | New VMs are cloned, the Talos Job re-runs and joins them. On **0 -> 1** the control plane is re-tainted automatically (live, no reboot). Then do the MetalLB step below. **With Longhorn:** the new workers join Longhorn by themselves (about a minute, plus the instance-manager image pull), but **existing volumes keep their current replica count**: a scale-down lowers it, a scale-up does not raise it again, and `replicaAutoBalance` only moves replicas, it never adds them. Raise each volume by hand once the new Longhorn nodes are `Ready` (see "Scaling down with Longhorn volumes"), and check the StorageClass: new volumes get its replica count regardless of how many workers exist. |
| **Remove workers** (N -> M, M >= 1) | **First run `hack/scale-down-check.sh <name> <M>`** (read-only: shows which pods are evicted, what would be lost, PDBs that would block, and the exact change; `--edit` rewrites `workerIPs` and `workers.count` for you when nothing is at risk). It uses `$KUBECONFIG` if set (the cluster's own kubeconfig), else fetches it from the manager. Edit `apps/talos-clusters/<name>.yaml`: remove the **last** IPs from `network.workerIPs` **and** lower `workers.count` (they must match). PR, merge. Free the IPs and VM IDs in the allocation doc afterwards. | Phase `ScalingDown`, condition `ScalingDown`. Per removed worker, highest index first: cordon, drain (honours PodDisruptionBudgets), `talosctl reset --graceful`, delete the Node, then stop and purge the VM. **The VM is only touched after the drain succeeded.** The Job refuses (exit 3) if local-path volumes are pinned to the node or pods have no controller; set annotation `platform.ellin.net/allow-data-loss: "true"` on the XR to accept the loss (remove it afterwards); with it set, the Job also deletes the PVCs and PVs pinned to the node after the drain, so a StatefulSet recreates its pod with a fresh volume on another node (no stale PVC or PV is left, but a PVC that nothing recreates, for example one created by hand, is gone and must be re-applied). A blocked drain (exit 4) leaves the node cordoned and the VM alone, and the condition `ScalingDown` shows `ScaleDownBlocked`. **The log of the last run** is kept in ConfigMap `scaledown-<name>-last` after the Job is gone: `kubectl -n talos-automation get cm scaledown-<name>-last -o jsonpath='{.data.log}'` (and `.data.result` for the exit code). Retry: fix the cause, then delete the **Job** `scaledown-<name>-r3` (not the Object). Do not change the count again while it runs. |
| **MetalLB `ignoreExcludeLB` after 0 -> 1** | In `clusters.yaml` remove the `metallb_ignore_exclude_lb: "true"` option from the cluster's `metallb` app, run `hack/render.py`, commit `clusters.yaml` + `clusters/<name>/`. | Still manual (backlog F8). Skipping it leaves the control plane serving LB IPs on a multi-node cluster. |
| **Apps, MetalLB range, hello host, per-app options** | Edit the cluster's entry in `clusters.yaml`, run `hack/render.py` (use `--check` in review), PR, merge. | The new cluster's own Flux syncs `main`; no XR change. Check `kubectl -n flux-system get kustomization` on the cluster. |
| **Platform/composition behaviour for all clusters** | Edit `apps/crossplane-api/` (composition, XRD) or `apps/crossplane-environment/` via PR. | Job pod templates are immutable: **bump `$rev`** in `composition.yaml` whenever a talos/verify/platform Job spec changes, or existing clusters never pick it up. Hand-applying to the manager is reverted by Flux unless you suspend `crossplane-api` (and resume it afterwards). |
| **Upgrade Talos** (patch or one minor) | Build the template and register it first (`hack/build-talos-template.sh`, EnvironmentConfig; see `docs/proxmox-datastore-acl-runbook.md` if a new storage is involved), then set `talosVersion` in `apps/talos-clusters/<name>.yaml`. PR, merge. | Rolling `talosctl upgrade`, control plane first. See "Upgrade Talos" below. Kubernetes upgrades are not automated yet. |
| **Rotate AWS credentials** | Update Secret `aws-credentials` on the manager. | The platform Job copies it only when it runs: also update `aws-credentials` in the `cert-manager` and `external-dns` namespaces of each existing cluster by hand. |

### Upgrade Talos

Edit `talosVersion` in the cluster's XR and merge. The composition sees that `spec.talosVersion` differs from `status.talosVersion` (what the cluster runs) and starts the Job `upgrade-<name>-<version>` (script `apps/crossplane-api/upgrade-cluster.sh`, shipped in ConfigMap `upgrade-cluster`). The XR shows phase `Upgrading`, then `Ready` when `status.talosVersion` equals the target.

What the Job does: checks first (no downgrade, at most one minor version at a time, the installer image exists for the schematic, every node answers, etcd and the API are healthy), then upgrades **one node at a time, control plane first**, with `talosctl upgrade --image factory.talos.dev/nocloud-installer/<schematic>:<version> --wait`. After each node it waits until the node reports the new version, is Ready, the API answers and (control plane) etcd is healthy, and gives the pods up to 10 minutes to settle back to how many were not ready before. Nodes already on the target are skipped, so a retry resumes. Timing seen on a manual run (demo1, one control plane): about 5 minutes for the upgrade, about 9 until all pods were back.

- **A single control plane loses the Kubernetes API while it reboots** (a few minutes). Accepted.
- **No etcd snapshot is taken yet** (backlog F2 open item: where to keep it). Take one by hand first if the cluster matters: `talosctl -e <cp> -n <cp> etcd snapshot <file>`.
- **The stored install image is not updated** (backlog F21): after the upgrade the node's machine config still names the old installer image, which only matters if the node is later reset or reinstalled.
- **New workers** added later are cloned from the template of the version the cluster was *created* with (`status.createdTalosVersion`), then upgraded by the Job. The VM and Talos Jobs never follow `talosVersion`, so a version change does not touch them.
- **The automation image's `talosctl`** is pinned in `image/Dockerfile` (`TALOS_VERSION`). Rebuild the image when you move to a new minor version.
- **Watch it:** `kubectl get taloscluster <name> -w`; log `kubectl -n talos-automation logs job/upgrade-<name>-<version-with-dashes>`; after it ends, `kubectl -n talos-automation get cm upgrade-<name>-last -o jsonpath='{.data.log}'`.
- **If it fails** the XR condition `Upgrading` shows `UpgradeFailed` with the hint. Read the log, fix the cause, then delete the Job (not the Object): the Object recreates it and the nodes already upgraded are skipped. Exit codes: 2 bad input or a node that does not answer, 3 refused (downgrade, more than one minor, image missing, etcd unhealthy), 4 an upgrade failed, 5 a node did not come back healthy (later nodes are untouched).
- **Check the result:** `talosctl -e <cp> -n <node> version` for each node.
- **Tests without a cluster:** `hack/composition-test/upgrade-script-test.sh` (the script with mocked tools) and `hack/composition-test/harness.py` (the composition).

### Scaling down with Longhorn volumes

The scale-down Job does the Longhorn steps itself (when the Longhorn CRDs exist; `LONGHORN=0` in the Job env turns that off). A volume's replicas cannot share a node, so with fewer workers than replicas a volume cannot stay healthy; the Job therefore, in order:

1. **Lowers every volume with more replicas than workers kept** to the number kept (`spec.numberOfReplicas`). This is a deliberate loss of redundancy and is logged per volume. The StorageClass is not changed: a note is printed when it still asks for more replicas, because new volumes would stay degraded.
2. **Evicts each worker before draining it** (`allowScheduling: false`, `evictionRequested: true` on its `nodes.longhorn.io`) and waits until no replica is left on it and no volume is `degraded` (timeout `LONGHORN_EVICT_TIMEOUT`, default 1200 s per worker). The instance-manager PodDisruptionBudget would otherwise block the drain. If the eviction does not finish the Job exits **6** and leaves the VM alone.
3. **After the Kubernetes node is deleted** removes the stale `nodes.longhorn.io` object if it lingers (only when it holds no replicas) and waits for the volumes to be healthy before the next worker.

**Warning: the Job has a time limit.** The scale-down Job is killed after `activeDeadlineSeconds: 3600` (1 hour, `composition.yaml`) in total, but the waits add up: up to 20 min for the first healthy-volume wait, then per removed worker up to 20 min of eviction (`LONGHORN_EVICT_TIMEOUT`) plus a 10 min drain (`DRAIN_TIMEOUT`) and a 5 min reset, plus the wait for healthy volumes afterwards. Removing 2 or more workers in one change can therefore hit the limit in the worst case, and the Job then ends with `DeadlineExceeded` partway (a worker may be evicted and cordoned, its VM still there). The script is idempotent: fix the cause, delete the **Job** (not the Object) and it carries on. What we measured: 3 nearly empty 1 GiB volumes were rebuilt in about 2.5 minutes on `longhorn-f1` (`pve`, `local-lvm`). **Not tested on iSCSI-backed disks** (for example a cluster whose `spec.storage` is the TrueNAS storage): all the timings above are from `local-lvm`, and replica rebuilds over iSCSI, a slow link between `pve` and the storage, are where the timeout is a real worry. On local disks 20 GB volumes should be fine. The time is dominated by the data actually written (replicas are sparse files), the disk and the link, and was **not measured at larger sizes**. Planning figure: our volumes stay at or below 20 GB, so on local storage scale down **one worker per change** (each Job then needs well under the hour). On iSCSI-backed disks time one eviction before relying on it, and raise `activeDeadlineSeconds` in `composition.yaml` first when removing several workers at once or when rebuilds are slow (many volumes, `concurrentReplicaRebuildPerNodeLimit` of 2). Check `kubectl -n longhorn-system get volumes.longhorn.io` for `actualSize` to see how much data a rebuild has to copy.

Retry after exit 6: look at `kubectl -n longhorn-system get replicas.longhorn.io,volumes.longhorn.io` (usually not enough room or a worker that is not ready), fix it, delete the **Job** (not the Object). The Longhorn node keeps scheduling off until the Job is retried; undo with `kubectl -n longhorn-system patch nodes.longhorn.io <worker> --type merge -p '{"spec":{"allowScheduling":true,"evictionRequested":false}}'` if you abandon the scale-down.

**Scale-up does not restore replicas** (verified on `longhorn-f1`, 1 -> 3 workers: the volumes stayed at 1 replica, all on the first worker, until raised). New workers join Longhorn, but existing volumes stay at their lowered replica count (`replicaAutoBalance` only moves replicas). Raise them by hand once `kubectl -n longhorn-system get nodes.longhorn.io` shows the new workers `Ready`, and keep the count at or below the number of workers: `kubectl -n longhorn-system patch volumes.longhorn.io <volume> --type merge -p '{"spec":{"numberOfReplicas":3}}'` for each volume; three 1 GiB volumes rebuilt in about 2.5 minutes on `longhorn-f1`.

Manual steps (before this was automated; still valid with `LONGHORN=0`): list volumes with `kubectl -n longhorn-system get volumes.longhorn.io -o custom-columns=NAME:.metadata.name,REPLICAS:.spec.numberOfReplicas,ROBUSTNESS:.status.robustness`, lower each affected volume with `patch ... '{"spec":{"numberOfReplicas":N}}'`, evict the node with `patch nodes.longhorn.io <worker> ... '{"spec":{"allowScheduling":false,"evictionRequested":true}}'`, wait until `get replicas.longhorn.io -o wide` shows nothing on it and all volumes are `healthy`, then scale down; afterwards delete a lingering `nodes.longhorn.io <worker>`.

The `demo2` test showed the failure above (removing a worker without these steps). Steps 2 to 4 were then run on `demo3` (2 workers to 1, volume with 2 replicas): the volume stayed `healthy`, the scale-down Job completed and the Longhorn node object for the removed worker was already gone, so step 5 was not needed after a clean eviction (keep it as a check: `kubectl -n longhorn-system get nodes.longhorn.io`). Before the eviction `hack/scale-down-check.sh` warns that the instance-manager PodDisruptionBudgets allow 0 disruptions; that clears once the node has no replicas. See `docs/longhorn.md`, "Trial results (`demo3`)".

### Longhorn disk space: scheduling and deleted data

A Longhorn volume is **thin on disk but counted at full size for scheduling**. Seen on `longhorn-test` (2026-11-21): a 1 GiB RWX PVC with 3 replicas used ~49 MiB per replica (`actualSize`, mostly ext4 metadata), while each worker's disk counted 1.0 GiB as scheduled.

- **Disk usage:** each replica is a sparse file on the worker's data disk (`/var/mnt/longhorn`) that grows as data is written. A PVC of size S with R replicas uses at most S x R across the cluster, one copy per worker (plus snapshots, see below).
- **Scheduling:** when placing a replica, Longhorn counts the PVC's **full requested size** against the node's disk, not what is written. A worker accepts new replicas until (a) the scheduled sizes reach `(disk size - 10% reserved) x storage-over-provisioning-percentage` (default 100%, so ~45 GiB of PVC sizes on a 50 GB disk), or (b) real free space drops below 15% (`storageMinimalAvailablePercentage`). Past either, new volumes or rebuilds fail with `ReplicaSchedulingFailure`. No overcommit unless the over-provisioning setting is raised (for example 200%) in the Longhorn UI (Setting → General) or `settings.longhorn.io storage-over-provisioning-percentage`; that only makes sense while real usage stays low, because a full disk stops every replica on it.
- **Deleted data is not given back by itself:** deleting files inside the volume does not shrink the replicas; the blocks are freed only after a filesystem trim. Run it from the UI (Volume → the volume → Trim Filesystem; the volume must be attached) or as a Longhorn recurring job of type `filesystem-trim`. RWX volumes, the share-manager's NFS mount, and `volumeMode: Block` behave differently; check the Longhorn docs before relying on trim there.
- **Snapshots hold space:** each snapshot keeps the blocks changed since the one before, and a trim cannot free blocks a snapshot still references. No recurring snapshot jobs are configured, so this only matters for snapshots taken by hand: delete old ones in the UI.

Check usage (cluster's own kubeconfig):

```bash
# PVC size vs what is actually written, per volume
kubectl -n longhorn-system get volumes.longhorn.io -o custom-columns=NAME:.metadata.name,SIZE:.spec.size,ACTUAL:.status.actualSize,REPLICAS:.spec.numberOfReplicas
# per worker disk: maximum, available, and scheduled (the sum of the PVC sizes placed there)
kubectl -n longhorn-system get nodes.longhorn.io -o jsonpath='{range .items[*]}{.metadata.name}{range .status.diskStatus.*}{"  max="}{.storageMaximum}{" avail="}{.storageAvailable}{" scheduled="}{.storageScheduled}{end}{"\n"}{end}'
```

**Not supported yet: do not try**
- **Reducing to 0 workers** (N -> 0): not supported; the control plane would need its taint removed again. Remove workers down to 1, or rebuild.
- **Removed worker still listed by `talosctl health`**: the scale-down resets the node through the control plane (`talosctl -e <controlPlaneIP> -n <worker> reset`) so it leaves Talos discovery. If the reset fails on a node that still answers, the Job exits 5 and leaves the node and VM alone (fix it, delete the Job to retry). The platform's Talos layer also names its nodes explicitly for `talosctl health` (`WORKER_IPS`), which needs the `ellinj/talos-automation:dev` image rebuilt; until then a stale member can hold the health check for up to its 10 minute timeout.
- **Changing CPU, memory or disk** of an existing node: clone Jobs skip VMs that exist, so nothing changes. Rebuild the cluster instead.
- **Talos / Kubernetes upgrades** by editing `talosVersion` / `kubernetesVersion`: no upgrade logic yet (backlog F2); templates exist only for `v1.14.5`.
- **Choosing the datastore per cluster**: set `spec.storage` on the XR to a Proxmox storage ID (for example your TrueNAS NFS storage). It applies to both the system and data disks and defaults to the node's `storage` in the EnvironmentConfig. The storage must already exist on the target node; set it before the first apply, because existing VMs are not moved. **The Proxmox API token also needs rights on the new storage**, or the clone Job fails with `Permission check failed (/storage/<id>, Datastore.AllocateSpace)`. On the `pve` host: `pveum acl modify /storage/<id> --users talos-provisioner@pve --roles TalosProvisioner` and the same with `--tokens 'talos-provisioner@pve!bootstrapper'` (with privilege separation on, a token's rights are the intersection of the user's and the token's ACLs, so **grant the same role to both** `--users talos-provisioner@pve` and `--tokens 'talos-provisioner@pve!bootstrapper'`, as the existing `/storage/local-lvm` entries do). Step-by-step with verification: `docs/proxmox-datastore-acl-runbook.md`. If the clone Job already hit its backoff limit, delete it (`kubectl -n talos-automation delete job clone-<cluster>-<node>`) and the composition recreates it. Avoid network storage for control planes you intend to keep (etcd fsync latency).
- **Kubernetes upgrades** by editing `kubernetesVersion`: no upgrade logic yet (backlog F2, later step). Talos upgrades work: see "Upgrade Talos" above.
- **Choosing the datastore per cluster**: set `spec.storage` on the XR to a Proxmox storage ID (for example your TrueNAS NFS storage). It applies to both the system and data disks and defaults to the node's `storage` in the EnvironmentConfig. The storage must already exist on the target node; set it before the first apply, because existing VMs are not moved. **The Proxmox API token also needs rights on the new storage**, or the clone Job fails with `Permission check failed (/storage/<id>, Datastore.AllocateSpace)`. On the `pve` host: `pveum acl modify /storage/<id> --users talos-provisioner@pve --roles TalosProvisioner` and the same with `--tokens 'talos-provisioner@pve!bootstrapper'` (with privilege separation on, a token's rights are the intersection of the user's and the token's ACLs, so **grant the same role to both** `--users talos-provisioner@pve` and `--tokens 'talos-provisioner@pve!bootstrapper'`, as the existing `/storage/local-lvm` entries do). If the clone Job already hit its backoff limit, delete it (`kubectl -n talos-automation delete job clone-<cluster>-<node>`) and the composition recreates it. Avoid network storage for control planes you intend to keep (etcd fsync latency).
- **Placement per role** (F31, #88): the control plane and the workers can use a different node and storage, for example the control plane on `local-lvm` (etcd fsync latency) and the workers on the NAS. Set `spec.controlPlane.node` / `.storage` and `spec.workers.node` / `.storage` (CLI: `--cp-node`, `--cp-storage`, `--worker-node`, `--worker-storage`). Each field defaults to `spec.node` / `spec.storage`, then to the role's node entry in the EnvironmentConfig (`defaultNode`, that node's `storage`). The template, the bridge and the cloud-init storage follow the role's node, so a role on a node needs a template there for the cluster's Talos version (the render stops with `no Proxmox template ... on node <n> (<role>)` otherwise). Workers share these values unless placed one by one (next item). A linked clone still needs the template's disk on the role's storage, otherwise the clone script falls back to a full clone. **The fields only decide where VMs are first cloned**: changing them on a running cluster moves nothing (that is F19, #69), and the token needs rights on every storage you name. Example: `hack/new-talos-cluster.sh demo --workers 2 --cp-storage local-lvm --worker-storage truenas-fast-storage`. Test: `hack/composition-test/harness.py` (P1-P9).
- **Placement per worker** (#108): `spec.workers.placement` is a list where entry 1 is `<name>-w-1`, entry 2 is `<name>-w-2`, and so on. Each entry takes `node` and/or `storage`; `{}` or a missing entry means the default. CLI: `--worker-placement N=NODE[:STORAGE]`, comma separated, for example `hack/new-talos-cluster.sh demo --workers 3 --node pve --worker-placement 2=pve2`. Node: the entry, `workers.node`, `spec.node`, then `defaultNode`. Storage: the entry, `workers.storage`, `spec.storage`, then that node's `storage`. A placed worker on a node other than `templateNode` needs a storage listed in the EnvironmentConfig's `sharedStorages`. The list cannot be longer than `workers.count`. **Do not edit the entry of a worker that already exists**: nothing moves, and Crossplane reports an immutable-field error on its clone Job. Spreading workers does not make the single control plane highly available, and NAS-backed disks and the cloud-init drives still depend on the NAS. Test: harness W1-W10.
- **Cloning across nodes needs shared target storage.** Templates live on one node (`pve`). A VM on another node (`--node pve2`) can only be cloned onto a **shared** storage (Proxmox error `can't clone to non-shared storage`), so set that node's `storage` to a shared one. If that storage is a network/plugin storage, set the node's `cloudInitStorage` (for example `local-lvm`) so the cloud-init drive stays local: starting a VM whose cloud-init ISO is on the `truenasplugin` iSCSI LUN fails with `Insecure dependency in exec while running with -T switch`. Moving the cloud-init drive needs the privilege `VM.Config.CDROM` on `/vms` for the API token's role (`403 ... VM.Config.CDROM` otherwise): `pveum role modify TalosProvisioner --append 1 --privs VM.Config.CDROM` (`--append 1` keeps the existing privileges). The clone script applies the move to a new VM and to an existing stopped VM, so a retry after fixing the privilege recovers the VM.
- **Linked or full clone** (`spec.cloneType: linked|full`, default `linked` from the EnvironmentConfig `vm.cloneType`): a linked clone is a snapshot-based clone of the template disk. It takes seconds on the TrueNAS storage (a full clone of the 64 GiB disk took 5 to 11 minutes, depending on which node's NIC does the copy), but it shares blocks with the template, so **the template (and its VM ID) must be kept while any VM cloned from it exists**; a Talos upgrade in place does not change that (the VM only reads unchanged blocks from the template). A linked clone cannot change storage, so the clone script falls back to a full clone, and says so in the Job log (`note: ...`), when the template is not a template or its system disk is not on the cluster's storage. Use `cloneType: full` for a cluster that must not depend on a template. **A role on a storage other than its node's default template storage always gets a full clone** (for example workers on `truenas-fast-storage` on `pve`, whose template `9100` is on `local-lvm`): 5 to 11 minutes per VM on the NAS, not seconds. That is accepted for now; a lookup that follows the storage is #107. It only affects VMs cloned afterwards. Test: `hack/composition-test/clone-script-test.sh`.
- **Script changes need the image rebuilt and pushed.** The workflow `.github/workflows/talos-automation-image.yml` builds `ghcr.io/jeffellin/talos-automation` (tags `<sha>`, `talos-v1.14.5`, `latest`) when `image/` changes on `main`; the Jobs still run the hand-built `ellinj/talos-automation:dev` from Docker Hub until `talos.image` in the EnvironmentConfig is switched to the GHCR image (issue #77). The Jobs use `imagePullPolicy: Always`, so the next Job picks up a new image under the same tag.
- **Moving a cluster to another Proxmox node**, or building on `pve2`/`pve3`: only `pve` has a template.

## 3. Delete a cluster

Deleting is two steps by design (D15): destroying the VMs is explicit, and removing the object is blocked until that has happened.
A plain `kubectl delete taloscluster` is refused with a message explaining this.

1. **Tear down (destroys VMs and manager-side Secrets).** Preferred, through Git (no hand-edited YAML): `hack/new-talos-cluster.sh --teardown <name>` writes the
   annotation into `apps/talos-clusters/<name>.yaml` correctly (inside `metadata.annotations`, quoted `"true"`); PR and merge, and Flux applies it. Or directly on the manager
   (Flux reverts this if the Git file lacks the annotation, so only for a quick test):
   ```bash
   kubectl -n default annotate taloscluster <name> platform.ellin.net/teardown=true
   kubectl get taloscluster <name> -w                    # wait for PHASE=TornDown (about a minute)
   kubectl -n talos-automation logs job/teardown-<name>-r3
   ```
   Before the VMs go, the Job cleans up DNS (F13): it pauses Flux on the child (Kustomizations, HelmReleases, ResourceSets), deletes the cluster's Ingresses, HTTPProxies and
   LoadBalancer Services, and waits up to 5 min for external-dns (`policy: sync`) to remove the records. This is best effort: an unreachable cluster or a missing log line only
   prints `WARNING` in the Job log, and records may remain (check Route53). If the Job fails before the VMs are destroyed it resumes Flux. Skip with `DNS_CLEANUP=0`.
   The Job stops and purges only VMs named `<name>-(cp|w)-N` that carry the tags `talos` and their own name (workers first, then the control plane), then deletes
   `<name>-talos-secrets`, `-talosconfig`, `-kubeconfig`, `-age-key`. It refuses to touch `lab-manager`. It cannot be undone; the cluster's data is gone.
2. **Remove it from Git, then Flux deletes the XR.** From the worktree:
   ```bash
   hack/new-talos-cluster.sh --remove <name>     # exact inverse of create: XR file, kustomization line, clusters.yaml entry, clusters/<name>/ (also cleans leftovers if some are already gone)
   ```
   PR and merge. Flux prunes the XR (allowed because it is `TornDown`). Do not `kubectl delete` the XR while it is still in Git: Flux would recreate it and rebuild the cluster.
3. **Manual cleanup.**
   - Free the IPs, VM IDs and the MetalLB range in `~/homelab/terraform/VLAN10-IP-ALLOCATION.md` (the teardown Job prints what to free) and commit it there.
   - **Stale DNS:** the teardown Job now removes the records (see step 1) when the cluster is reachable; records from clusters torn down **before** F13 (e.g. `slow2`) and any WARNING cases remain. Original note: the deleted cluster's external-dns never gets to remove its Route53 records (`hello-<name>.ellin.net` A and TXT records, TXT owner id = `<name>`). Check Route53 and delete them.
   - Delete any kubeconfig/talosconfig files you saved locally.
4. **Override:** `kubectl annotate taloscluster <name> platform.ellin.net/allow-delete=keep-vms` lets the object be deleted **without** destroying the VMs
   (for example to hand the VMs to something else). The VMs and Secrets stay behind; you own them.

**Verified on `myapp` (2026-11-09):** teardown, then removal from Git, then Flux's prune of the XR worked with no issues: the XR, its Jobs and its Secrets are gone, the VMs are
gone from Proxmox, and `talos-clusters` stayed Ready (the delete protection let the prune through because the XR was `TornDown`). Also verified on `f4test`: putting the `teardown` annotation in the XR file in Git (`metadata.annotations`, value **quoted** `"true"`) and merging it makes Flux apply it and the teardown run to `TornDown`.
Not yet verified: the `allow-delete: keep-vms` override, and recreating a cluster by removing the teardown annotation.

**YAML traps hit while doing it:** `annotations:` belongs *inside* `metadata` (at the top level Flux rejects the file: `.annotations: field not declared in schema`); the value must be a
quoted string (`true` unquoted is a boolean and fails to decode); a block-style `name: f4test,` keeps the comma in the name. Check a file before pushing it:
`kubectl apply --dry-run=server -f apps/talos-clusters/<name>.yaml`. A rejected file leaves the cluster untouched but stalls `talos-clusters` on the old revision, and a burst of commits to `main`
keeps the dependency chain (`crossplane` -> `crossplane-config` -> `crossplane-api` -> `talos-clusters`) showing `DependencyNotReady` until it catches up; kick the stalled Kustomizations with the reconcile annotation. Still manual afterwards: the allocation doc rows and stale Route53 records.

## 4. Onboard an existing cluster (SOPS path)

For a cluster that Crossplane did not build (kubeadm, k3s, terraform, a Talos cluster built by hand, `lab-manager` itself). It gets the platform apps from Git
but is **not** managed by Crossplane: no XR, no teardown flow, the manager does not know about it. Its secrets are SOPS files in Git, encrypted to your admin
age key and to a key for that cluster.

Prerequisites: a working Kubernetes cluster and its kubeconfig; it can reach GitHub, `ghcr.io` and the Helm chart repos (the repo is public, so no deploy key);
`op` signed in (for the AWS credentials). Work from a checkout of `main` with the current scripts, on a branch off `origin/main`.

1. **Add the cluster to `clusters.yaml`.** Copy the `lab-manager` or `talos-test` entry and change the name, apps, MetalLB range (reserve it in `VLAN10-IP-ALLOCATION.md`),
   `external_dns_txt_id` and hello host. Set `metallb_ignore_exclude_lb: "true"` only for a single-node cluster. The script in step 2 fails if the entry is missing.
2. **`hack/new-sops-cluster.sh <name>`.** Creates `~/.config/sops/age/<name>.agekey` and `keys/<name>.pub`, drops `*.example.yaml` skeletons for apps that need secrets,
   and renders with `--allow-incomplete`, so `.sops.yaml` gets a rule for the cluster and `clusters/<name>/` exists. **Back up the new `.agekey`** (1Password): without it
   Flux on that cluster cannot decrypt its secrets. The key lives only on the machine where you ran the script.
3. **Secrets.** `hack/seed-secrets.sh <name>` builds and encrypts the AWS credentials from 1Password (`op://HomeLab/r53-aws`) into the cert-manager and external-dns
   secret files. Any other declared secret: `cp x.example.yaml x.sops.yaml`, fill it in, `sops --encrypt --in-place x.sops.yaml`.
4. **`hack/render.py`** (no flags). This is the gate: it must pass with no errors. It fails and lists any declared secret that is missing or not encrypted.
5. **Commit and merge** the `clusters.yaml` entry, `keys/<name>.pub`, `.sops.yaml`, `clusters/<name>/` and the encrypted `*.sops.yaml` files. Never commit while step 4 fails:
   the cluster's Flux would try to apply secret files that are not there.
6. **Bootstrap, last.** On the machine that holds the age key:
   ```bash
   KUBECONFIG=<that cluster's kubeconfig> bootstrap/bootstrap.sh <name>
   ```
   It installs the Flux Operator, creates `flux-system/sops-age` from `~/.config/sops/age/<name>.agekey` (or `$AGE_KEY_FILE`), and applies a `FluxInstance` syncing
   `clusters/<name>` from `main`. `KUBECONFIG` must be set explicitly, so the wrong cluster is never targeted.
7. **Verify** on that cluster: `kubectl -n flux-system get kustomization` (all Ready), the LoadBalancer IP answers, and the hello URL returns 200 with a Let's Encrypt cert
   (`curl --resolve`, the Pi's DNS lags for new names). Commit the allocation-doc rows in the terraform repo.

Bootstrap comes last because the cluster's Flux reads `main` the moment it starts: unmerged files or undecryptable secrets mean it syncs nothing or fails.
The cluster does not have to exist for steps 1-5; the keys do not depend on it.

**Day 2 (untested for a live cluster)**
- Change apps, MetalLB range or options: edit the entry in `clusters.yaml`, run `hack/render.py`, PR. The cluster's own Flux picks it up.
- Add or rotate a secret: edit/encrypt the `.sops.yaml` file, `hack/render.py`, PR. To rotate recipients: `hack/render.py`, then `sops updatekeys <file>` per file.
- Removing a cluster: removing it from Git while it is live may make its Flux prune what it applied. Treat decommissioning as a deliberate step (tear down or wipe the cluster
  first) and verify the behaviour on a throwaway cluster before relying on it. There is no `--remove` for the SOPS path.

## 5. Back up and restore the `lab-manager` secrets

Some secrets exist only on the machine that built `lab-manager` and are **not in Git**. Back them up to the MinIO S3 (`s3.ellin.net`, bucket `terraform-homelab`, prefix `lab-manager-secrets/`), encrypted with a passphrase. Issue #89.

**What is backed up** (`hack/backup-lab-manager-secrets.sh`):
- `~/.config/sops/age/keys.txt`: the **admin age key**. It is a recipient of every SOPS file in Git; without it you cannot edit or re-encrypt them.
- `~/.config/sops/age/*.agekey`: the cluster keys (`lab-manager.agekey` decrypts `lab-manager`'s secrets; the old test clusters' keys come along and are harmless).
- `_talos/lab-manager/secrets.yaml`: the cluster's Talos PKI and tokens. **This is the one irreplaceable cluster file**; `talos-gen-config.sh` never overwrites it.
- `_talos/lab-manager/talosconfig`: kept for convenience. `controlplane.yaml`, `patch.yaml` and `kubeconfig` are not backed up because they regenerate from `secrets.yaml` and the script (kubeconfig from the running cluster).

**Back up** (interactive: `age` asks for a passphrase twice; **store it in 1Password at once**, there is no recovery):
```bash
export AWS_ACCESS_KEY_ID=<minio key> AWS_SECRET_ACCESS_KEY=<minio secret>   # the MinIO credentials, not the Route53 ones
hack/backup-lab-manager-secrets.sh        # AWS_CA_BUNDLE=/path/ca.pem if the MinIO certificate is private
```
The object is named `lab-manager-secrets-<date>.tar.gz.age`; a second run on the same day overwrites it. Delete older ones once a restore of the newest has been tested.

**Check the contents** (nothing is written to disk):
```bash
aws --endpoint-url https://s3.ellin.net s3 cp s3://terraform-homelab/lab-manager-secrets/<file>.tar.gz.age - | age -d | tar -tzvf -
```
Expect `keys.txt`, the `*.agekey` files, `secrets.yaml` and `talosconfig`.

**Restore** into a throwaway directory first, then copy files back:
```bash
d=$(mktemp -d) && chmod 700 "$d"
aws --endpoint-url https://s3.ellin.net s3 cp s3://terraform-homelab/lab-manager-secrets/<file>.tar.gz.age - | age -d | tar -xzf - -C "$d"
# age keys -> ~/.config/sops/age/ (mode 600); secrets.yaml and talosconfig -> _talos/lab-manager/
rm -rf "$d"        # it holds plaintext keys
```

**Recreate the cluster's identity** from `secrets.yaml`: put it in `_talos/lab-manager/`, run `image/scripts/talos-gen-config.sh lab-manager <controlPlaneIP>` (it keeps the existing `secrets.yaml` and regenerates `controlplane.yaml`, `patch.yaml` and `talosconfig`), apply and bootstrap, then fetch a new kubeconfig. The restored cluster has the same Talos identity, so existing `talosctl` clients keep working.

**Not covered** by this backup: etcd data (Flux and the XRs in Git rebuild the platform and the clusters, but anything created by hand on the manager is gone); the Secrets that exist only on the manager (`proxmox-token`, `aws-credentials` and every child cluster's `<name>-talos-secrets`, `-talosconfig`, `-kubeconfig`, `-age-key`), which need VM snapshots or a re-seed (#65). A full restore has not been tested end to end.

## Troubleshooting

| Symptom | Look at | Likely cause / fix |
|---|---|---|
| Stuck in `VMsCreating` | `kubectl -n talos-automation logs job/clone-<name>-cp-1-r3` | Proxmox API/token error, template missing, VM ID already in use by something else. |
| Stuck in `TalosApplying` | `logs job/talos-<name>-r3` | Node not reachable on 50000/6443 from the manager, wrong IPs, slow install (up to 15 min wait). Safe to wait; Job retries twice. |
| `PlatformApplying` for a long time | `logs job/platform-<name>-r3` | `clusters/<name>/` not on `main` (the Job says so and fails), GitHub download 504s (retried), a cluster app not Ready (the Job prints the count). On the cluster: `kubectl -n flux-system get kustomization,helmrelease -A`. |
| XR `Synced=False` | `kubectl describe taloscluster <name>` | Composition render error or an Object stuck: `kubectl get objects.kubernetes.m.crossplane.io -A`. An Object stuck deleting after a Job-spec change: clear its finalizer, delete the old Job. |
| `crossplane-api` Kustomization not Ready | `kubectl -n flux-system get kustomization crossplane-api` | Flux variable substitution chokes on `${...}` in new manifests (the `destroy-cluster` ConfigMap carries `kustomize.toolkit.fluxcd.io/substitute: disabled` for this reason); or `suspend: true` left on after hand testing. |
| `new-sops-cluster.sh` fails with `KeyError` | The cluster is not in `clusters.yaml` yet (step 1 of section 4); it is also not the script for Crossplane-built clusters (`new-talos-cluster.sh`). |
| `PlatformApplying`, Job says `timed out waiting for Flux`; HelmReleases `Stalled: RetriesExceeded: Failed to install after 1 attempt` | `kubectl get helmrelease -A` on the new cluster (its own kubeconfig) | Slow image pulls: pods became Ready after the install timeout and Flux does not retry (backlog F20). Reset: `kubectl -n <ns> annotate --overwrite hr <name> reconcile.fluxcd.io/requestedAt=$(date +%s) reconcile.fluxcd.io/resetAt=$(date +%s)`. `external-dns` crash-looping on `httpproxies` is a cascade (contour not installed yet); it heals after contour. A `longhorn` HelmRelease in uninstall remediation is refused by the uninstall guard (`deleting-confirmation-flag` false); set it to `true` or delete the `longhorn-system` namespace, then reset the HelmRelease. |
| `talos-clusters` Kustomization stuck `Reconciling` on an old revision; a new XR or scale-down in Git is not applied | `kubectl -n flux-system get kustomization talos-clusters -o yaml` on the manager | Its health check waits for every TalosCluster to be Ready (10 minute timeout), so one unhealthy cluster (for example stuck in `PlatformApplying`) blocks changes to all of them. Fix or tear down the unhealthy one, or wait out the timeout; kick with `reconcile.fluxcd.io/requestedAt` on `gitrepository/flux-system` and `kustomization/talos-clusters`. |
| Teardown annotation added with `kubectl` disappears and the cluster rebuilds | `kubectl get taloscluster <name> -o jsonpath='{.metadata.annotations}'` | Flux reapplies the XR file from Git, which has no annotation. Put `platform.ellin.net/teardown: "true"` in `apps/talos-clusters/<name>.yaml` and merge (section 3). |
| Delete refused | the admission message | Working as designed: tear down first (section 3). |
| Cert not issued / hello not 200 | `kubectl get certificate,challenge -A` on the cluster | DNS-01 delay (wait a few minutes); wrong `aws-credentials` in the cluster namespaces. |

**Rules of thumb**
- Never delete cluster VMs by hand in Proxmox when the XR exists: the composition would just recreate them as fresh, unconfigured nodes. Use teardown.
- Never hand-edit `clusters/<name>/` (generated; `hack/render.py --check` fails) or the XR's composed Jobs.
- Check a policy or CRD actually exists before testing against it (a premature delete once removed an XR).
- Anything that destroys VMs, or touches `lab-manager`, is worth a second look before you run it.
