# GitOps without stored credentials

**Argo CD deploys to another Kubernetes cluster, and never holds a permanent password, token or kubeconfig for it.**

**All access to the target goes through the Teleport proxy. Argo CD needs no direct network path to that cluster**: it only has to
reach Teleport, and the target's agent makes its own outbound connection to Teleport.

```mermaid
flowchart LR
    subgraph A["lab-demo cluster"]
        tbot["tbot"]
        argo["Argo CD"]
    end

    T{{"Teleport proxy<br/>identity + access + audit"}}

    subgraph B["gitops-target cluster"]
        agent["Teleport agent"]
        app["namespace: gitops-app"]
    end

    tbot -- "① proves who it is" --> T
    tbot -- "② hands over a short-lived credential" --> argo
    argo -- "③ deploys" --> T
    agent == "outbound tunnel" ==> T
    T -- "④ only what the bot is allowed,<br/>back down the tunnel" --> agent
    agent --> app
```

## The story

| | What happens | Why it matters |
|---|---|---|
| ① | `tbot` joins Teleport as a **bot**, using its Kubernetes identity | There is no secret to create, copy or leak |
| ② | It gives Argo CD a credential that lasts about **an hour**, renewed every 20 minutes | A stolen credential soon expires |
| ③ | Argo CD deploys **through the Teleport proxy**, not to the cluster's API server | No direct path, VPN or open inbound port to the target is needed: its agent dials out |
| ④ | Teleport and Kubernetes enforce **what the bot may do** | One cluster, one namespace, nothing else |

Every request goes through Teleport, so it lands in the **audit log** under the bot's name.

## What the bot can do

Machines get their own roles, separate from people, and their names start with `bot-`.

| | |
|---|---|
| Bot | `gitops-argocd` |
| Role | `bot-gitops-argocd-deploy` |
| Which clusters | Only those labelled `demo=gitops` and `function=target` |
| Where in the cluster | Only the namespace `gitops-app` |
| Cluster-wide changes | None |

Access follows **labels**, not cluster names. A new cluster with the same labels is picked up automatically; one without them stays invisible.

## Show it live

1. **Argo CD → Settings → Clusters:** `gitops-target` is there, though nobody added it by hand.
2. **Argo CD → Applications → guestbook-test:** synced and healthy on the other cluster.
3. **Teleport → Audit Log:** the Kubernetes requests made by `bot-gitops-argocd`.
4. **Git:** the bot's whole permission set is one short file, [`bot-gitops-argocd.yaml`](../apps/teleport-rbac/bot-gitops-argocd.yaml).

<details>
<summary>Engineer notes</summary>

**Where things live**

| Piece | Path |
|---|---|
| Teleport | `apps/teleport` |
| Bot, role, join tokens | `apps/teleport-rbac` |
| `tbot` | `apps/tbot` |
| Agent on each cluster | `apps/teleport-kube-agent` |
| Kubernetes bindings on the target | `apps/teleport-access-target` |
| Which cluster gets what | `clusters.yaml` |

**Joining:** Teleport trusts each cluster's public service account signing keys (`static_jwks`). If `lab-demo` or `gitops-target` is rebuilt,
update the keys in the token files (`kubectl get --raw /openid/v1/jwks`).

**Not in Git:** Argo CD itself, the `argocd-server-lb` Service, the `guestbook-test` Application and the Teleport license Secret.

**Target not showing in Argo CD?** `kubectl -n argocd rollout restart deploy/tbot`, then check `kubectl -n argocd logs deploy/tbot`.

</details>
