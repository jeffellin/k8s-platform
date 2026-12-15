# LXCContainer XRD: plan

Status: plan only, nothing built (2026-12-15). Nothing here has been run against Proxmox or Teleport yet; items marked **unconfirmed** are
assumptions to verify before relying on them.

Goal: create a Proxmox LXC container from a Git commit, the way a `TalosCluster` creates VMs, and have it join Teleport (`tk710.ellin.net`,
running on `teleport-homelab`) as an SSH node, without a human minting a token.

## Shape

A new XRD, `LXCContainer` (`platform.ellin.net/v1alpha1`), with its own composition, on lab-manager. It follows the `TalosCluster` pattern
(`apps/crossplane-api/`): the composition renders Jobs through provider-kubernetes `Object`s, the Jobs call the Proxmox API with the same
token Secret (`talos-automation/proxmox-token`), and the XR reports `phase` and conditions. Much simpler than the Talos composition: no Talos,
verify or platform layer.

### Spec (draft)

| Field | Notes |
|---|---|
| `node`, `storage` | Defaults from the EnvironmentConfig `homelab`. The storage must allow `rootdir` content. |
| `template` | An OS template, e.g. `local:vztmpl/debian-12-standard_*.tar.zst`. LXC containers are created from a template, not cloned. |
| `network.ip` | Required. VM ID derived from it (`192.168.10.57` -> `10057`), per CLAUDE.md. IP and VM ID come from ip-manager. |
| `cpu`, `memoryMiB`, `swapMiB`, `diskGiB` | Defaults from a new `lxc:` block in the EnvironmentConfig. |
| `unprivileged` | Default true. |
| `nesting` | Optional (Docker/k3s inside). |
| `sshPublicKeys` | There is no cloud-init for LXC; this is the way in for provisioning. |
| `teleport.labels` | Labels the node carries in Teleport. |
| `startOnBoot`, `tags`, `mountPoints` | Optional. |

Status: `phase`, conditions `Created`, `Running`, `ProvisionReady`. Status fields must be declared in the XRD.

## There is no user_data for LXC

Proxmox LXC takes a hostname, network, DNS, a root `password` and `ssh-public-keys` at create time, and nothing that runs a script on first
boot. Alternatives considered: hookscript (runs on the Proxmox host; setting it probably needs `root@pam`, **unconfirmed**), `pct exec`
(host CLI only, not in the API), cloud-init inside a custom template (Proxmox does not supply a seed for containers), a baked template
(good for a common base, poor for per-container config). Chosen: **a Job SSHes in with the injected key and provisions**. A baked base
template can be added later to shorten that Job.

## Flow per XR

1. **Join and mint a token.** `tbot` joins Teleport with the Kubernetes `static_jwks` join method; a Job uses its identity with `tctl` to run
   `tctl tokens add --type=node --ttl=1h --labels=... --format=json`. The token goes into a Secret on lab-manager. `tctl tokens add` has no
   single-use option (checked with `--help` on the auth pod), so the token is deleted once the node has joined.
2. **Create the container.** `POST /nodes/{node}/lxc` with the SSH key, then start it. Idempotent: if the VM ID exists anywhere in the
   cluster, do nothing (or start it if stopped), as `clone-talos-vm.sh` does.
3. **Provision.** SSH in, install the agent, write the config, start it, wait for the node to appear in Teleport, delete the token, set
   `ProvisionReady`. Make the script idempotent (marker file) because Jobs re-run when the revision suffix is bumped.

## tbot and the JWKS join

From the Teleport docs (machine-workload-identity/deployment/kubernetes and the join-methods reference):

```yaml
kind: token
version: v2
metadata: {name: lxc-provisioner}
spec:
  roles: [Bot]
  bot_name: lxc-provisioner
  join_method: kubernetes
  kubernetes:
    type: static_jwks
    static_jwks:
      jwks: |
        {"keys":[...]}          # kubectl --kubeconfig <lab-manager> get --raw /openid/v1/jwks
    allow:
    - service_account: "<namespace>:tbot"
```

- The JWKS is the one of the cluster **where tbot runs (lab-manager)**, not of `teleport-homelab`. The docs do not say this in those words; it
  follows from what the Auth Service checks (the service account JWT was signed by the cluster tbot runs in).
- `static_jwks` stops working if the cluster's service account signing keys change (rotation, or rebuilding lab-manager): update the token
  then. Talos keeps these keys in its secrets bundle, so they should be stable otherwise (**unconfirmed**).
- Documented way to run tbot: the `teleport/tbot` Helm chart, long-running, writing an identity to a Secret named `tbot-out`. Plan: a Flux app
  `apps/tbot/` on lab-manager; the Jobs mount `tbot-out`. A one-shot mode exists in the config, but the CLI flag and Job use are
  **unconfirmed**; do not rely on it. The chart's service account name (`tbot` in the docs' example) is **unconfirmed**.
- `tctl` with the identity file: `tctl --auth-server=<address> -i <identity>` (the identity file has no address). Client may be at most one
  major version behind the cluster (Teleport Enterprise 19.0.3).
- The bot's role needs rules on `token` (create, read, list, delete) and `node` (list, read): **unconfirmed**, to be tested with a trial bot.
  A bot that can create tokens can add any node to the cluster, so keep the role narrow and restrict the token's `allow` to one service account.

## Agent install in the container

From the Teleport docs (server-access getting started):

```
curl "https://tk710.ellin.net:443/scripts/install.sh" | sudo bash       # picks edition and version for the cluster
teleport node configure --token=/path/to/token --proxy=tk710.ellin.net:443 --labels=env=... --output=file:///etc/teleport.yaml
systemctl enable --now teleport
```

Unconfirmed: that the install script runs non-interactively, and that the agent runs in an unprivileged LXC without extra settings.

## Teardown and delete protection

Same two-step pattern as `TalosCluster` (D15): annotate `platform.ellin.net/teardown=true`; a teardown Job removes the node and any leftover
token from Teleport with the bot identity (`tctl rm <resource type/name>`; the exact node resource name is **unconfirmed**), then destroys
the container; a ValidatingAdmissionPolicy blocks deleting the XR until the phase is `TornDown`. The destroy script only touches containers
whose name matches and that carry a specific tag, like `destroy-cluster.sh`.

## Permissions (to verify first)

- The `talos-provisioner` token needs LXC rights: `VM.Allocate`, `VM.Config.*`, `Datastore.AllocateSpace` on the rootfs storage,
  `Datastore.AllocateTemplate` on the template storage, `SDN.Use` on `vmbr1`. See `docs/proxmox-datastore-acl-runbook.md`.
- API tokens probably cannot create privileged containers or set most feature flags (those need `root@pam`), nesting aside
  (**unconfirmed**). Test by creating a throwaway container with `curl` and the token. If it is a limit, scope the XRD to unprivileged containers.
- Check that the storages allow `rootdir` (especially `truenas-fast-storage`) and that templates exist on each node.

## Prerequisites outside this plan

- **DNS for `tk710.ellin.net`.** The Job and the container both resolve it through the router, which currently returns nothing for it
  (cached NXDOMAIN, or rebind protection; **not yet diagnosed**). Fix it first or the agent can never join.
- **The automation image has no `tctl`.** Add the Teleport binaries, matched to the cluster's version, and an `ssh` client if missing
  (not checked). This is the one change that needs an image rebuild; the create/destroy scripts can live in a Flux-managed ConfigMap like
  `destroy-cluster.sh` (set `kustomize.toolkit.fluxcd.io/substitute: disabled`, since Flux envsubst breaks shell `${VAR}`).

## Layout in this repo

| Path | Contents |
|---|---|
| `apps/crossplane-lxc/` | XRD, composition, scripts ConfigMap, delete-protection policy, RBAC. Separate from `apps/crossplane-api` so the (already ~640 line) TalosCluster composition and its Flux rollout stay untouched. |
| `apps/tbot/` | the `tbot` Helm release on lab-manager |
| `apps/lxc-containers/` | the `LXCContainer` XRs, like `apps/talos-clusters/` (enabled on lab-manager only) |
| `hack/new-lxc.sh` | scaffold: allocates IP and VM ID from ip-manager (check that it accepts a type other than `vm`), writes the XR |
| `image/` | `tctl` and `ssh` added to the Dockerfile |

Keep this in `k8s-platform`: it shares the EnvironmentConfig, the Proxmox token, the image and the Flux sync, and the pieces change together.
Revisit only if the XRD needs consumers outside this platform.

## Implementation order

1. Fix DNS for `tk710.ellin.net` (router) and confirm it from a pod on lab-manager and from a throwaway container.
2. Permissions test: create and delete a throwaway LXC with the provisioner token; record what the token cannot do.
3. `tbot` on lab-manager: Flux app, JWKS token, trial bot role; prove `tctl tokens add` and `tctl rm` with the identity.
4. Image: add `tctl` and `ssh`; rebuild.
5. `create-lxc.sh` and the XRD/composition (create layer only); live test with one container.
6. Token and provision layers; prove the agent joins and `ProvisionReady` goes true.
7. Teardown and delete protection; prove the create, teardown, delete round trip.
8. `hack/new-lxc.sh`, ip-manager integration, docs.

## Open decisions

1. Enable the Teleport Kubernetes operator (`operator.enabled: true` in the chart, currently false; no Teleport CRDs on the cluster) so the bot,
   its role and the token are declarative? It would also put the `k8s-admin` role and users in Git. Whether the CRDs cover bots, tokens and
   roles is **unconfirmed**.
2. One `tbot` on lab-manager, or one per cluster that creates containers?
3. Which labels do nodes carry in Teleport (XR name, Proxmox node, environment)?
4. Name: `LXCContainer` or something shorter.
5. What the containers are for: sets the default template and the first provisioning script.
