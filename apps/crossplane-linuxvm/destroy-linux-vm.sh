#!/usr/bin/env bash
# Stop and destroy a LinuxVM's Proxmox VM (idempotent). Refuses unless the VM has this NAME and the tag "crossplane".
# Env: PVE_ENDPOINT PVE_TOKEN_ID PVE_TOKEN_SECRET PVE_INSECURE NAME VMID
set -euo pipefail
for v in PVE_ENDPOINT PVE_TOKEN_ID PVE_TOKEN_SECRET NAME VMID; do [[ -n "${!v:-}" ]] || { echo "$v is not set" >&2; exit 2; }; done
curl_args=(-sS -H "Authorization: PVEAPIToken=${PVE_TOKEN_ID}=${PVE_TOKEN_SECRET}")
[[ "${PVE_INSECURE:-1}" == 1 ]] && curl_args+=(-k)
api() { local m="$1" p="$2"; shift 2; curl "${curl_args[@]}" -X "$m" "${PVE_ENDPOINT}${p}" "$@"; }
wait_task() {
  local node="$1" upid="$2" st
  while :; do
    st="$(api GET "/nodes/${node}/tasks/${upid}/status" | jq -r '.data.status + " " + (.data.exitstatus // "")')"
    case "$st" in "stopped OK") return 0 ;; stopped*) echo "task failed: $st ($upid)" >&2; return 1 ;; esac
    sleep 2
  done
}
vm="$(api GET "/cluster/resources?type=vm" | jq -c --argjson id "$VMID" '[.data[] | select(.vmid == $id)][0] // empty')"
[[ -n "$vm" ]] || { echo "VM ${VMID} does not exist: nothing to do"; exit 0; }
node="$(jq -r .node <<<"$vm")"
[[ "$(jq -r .name <<<"$vm")" == "$NAME" ]] || { echo "VM ${VMID} is named '$(jq -r .name <<<"$vm")', not '${NAME}': refusing" >&2; exit 1; }
[[ ";$(jq -r '.tags // ""' <<<"$vm");" == *";crossplane;"* ]] || { echo "VM ${VMID} lacks the tag 'crossplane': refusing" >&2; exit 1; }
if [[ "$(jq -r .status <<<"$vm")" != stopped ]]; then
  echo "stopping..."; up="$(api POST "/nodes/${node}/qemu/${VMID}/status/stop" | jq -r '.data // empty')"; [[ "$up" == UPID:* ]] && wait_task "$node" "$up"
fi
echo "destroying..."; up="$(api DELETE "/nodes/${node}/qemu/${VMID}?purge=1&destroy-unreferenced-disks=1" | jq -r '.data // empty')"
[[ "$up" == UPID:* ]] && wait_task "$node" "$up"
echo "done: VM ${VMID} destroyed"
