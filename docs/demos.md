# Demos

This repo holds the platform. Each demo lives in its own repo and is synced onto clusters by the `demo-repo` app.
Example: the Teleport gitops / Argo CD demo, https://git.ellin.net/teleport-demos/argo-deployment.

## What the platform provides (assume it is there)

| | Where |
|---|---|
| Teleport, with its Kubernetes operator | `apps/teleport` on `teleport-homelab` |
| The `platform` Access List (owned by the user `jeff`), roles `platform-admin` and `platform-auditor` | `apps/teleport-rbac` |
| The Teleport agent on a cluster, with its labels (`scope`, `demo`, `function`) and join token | `apps/teleport-kube-agent`, `apps/teleport-rbac/token-*.yaml` |
| Which cluster gets which part of which demo | `clusters.yaml` |

## What a demo brings

Everything else, named with the demo's prefix (`gitops-`, `ssh-`, `db-`, ...) so demos never overwrite each other:

- Teleport roles `<demo>-*`, bot roles `bot-<demo>-*`, bots and their join tokens
- Access Lists `<demo>-*`; the demo's top list (`<demo>-managers`) is owned by the `platform` list, and owns the others
- Test users `<demo>-test-<persona>` (for example `ssh-test-operator`), each in one list, no direct roles
- Kubernetes objects on its clusters (namespaces, ClusterRoles, bindings) named `<demo>-*`, and groups `<demo>:<role>`

A demo may use platform objects by name (the `platform` list as an owner, `platform-auditor` as a grant). It never changes them.

## Adding a demo

1. In the demo repo, one directory per cluster role, for example `teleport-server/` (applied on `teleport-homelab`) and one per
   demo cluster.
2. In `clusters.yaml`, one `demo-repo` entry per cluster, each named `demo-<demo>`:

   ```yaml
   - name: demo-repo
     as: demo-ssh
     dependsOn: [teleport]          # only on teleport-homelab: the operator must be installed first
     options:
       demo_name: ssh
       demo_repo_url: https://git.example/ssh-demo.git
       demo_repo_branch: main
       demo_repo_path: teleport-server
   ```

3. `hack/render.py`, commit, push. Flux on each cluster syncs its directory.
4. List members and test user passwords are not in Git (the operator cannot manage them); set them with `tctl` as the demo's
   README says.
