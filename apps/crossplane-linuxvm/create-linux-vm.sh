#!/usr/bin/env bash
# Create a Linux VM from an Ubuntu cloud-init template via the Proxmox API (idempotent). Env (set by the composition):
#   PVE_ENDPOINT PVE_TOKEN_ID PVE_TOKEN_SECRET PVE_INSECURE  NAME VMID IP PREFIX GATEWAY NAMESERVER SEARCHDOMAIN
#   TARGET_NODE STORAGE TEMPLATE_ID TEMPLATE_NODE BRIDGE CLONE_TYPE CORES MEMORY_MIB DISK_GIB USERNAME SSH_KEYS (public keys, newline separated) TAGS (;-separated)
# Re-running when the VM ID exists is a no-op, except a stopped VM is started.
set -euo pipefail
for v in PVE_ENDPOINT PVE_TOKEN_ID PVE_TOKEN_SECRET NAME VMID IP PREFIX GATEWAY TARGET_NODE STORAGE TEMPLATE_ID TEMPLATE_NODE BRIDGE CORES MEMORY_MIB DISK_GIB USERNAME SSH_KEYS TAGS; do
  [[ -n "${!v:-}" ]] || { echo "$v is not set" >&2; exit 2; }
done
CLONE_TYPE="${CLONE_TYPE:-full}"; NAMESERVER="${NAMESERVER:-$GATEWAY}"; SEARCHDOMAIN="${SEARCHDOMAIN:-}"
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
call() {  # call METHOD PATH NODE [data args]
  local m="$1" p="$2" node="$3"; shift 3; local out data
  out="$(api "$m" "$p" "$@")"
  if ! jq -e '.data' >/dev/null 2>&1 <<<"$out" && jq -e '.errors // .message' >/dev/null 2>&1 <<<"$out"; then
    echo "API error on $m $p: $out" >&2; return 1
  fi
  data="$(jq -r '.data // empty' <<<"$out")"
  [[ "$data" == UPID:* ]] && wait_task "$node" "$data"
  return 0
}
echo "plan: clone ${TEMPLATE_ID} (on ${TEMPLATE_NODE}) -> VM ${VMID} '${NAME}' on ${TARGET_NODE}, storage ${STORAGE}, ${BRIDGE}, ip ${IP}/${PREFIX}, tags '${TAGS}'"

existing="$(api GET "/cluster/resources?type=vm" | jq -c --argjson id "$VMID" '[.data[] | select(.vmid == $id)][0] // empty')"
if [[ -n "$existing" ]]; then
  vm_node="$(jq -r .node <<<"$existing")"; st="$(jq -r .status <<<"$existing")"
  if [[ "$st" == stopped ]]; then echo "VM ${VMID} exists on ${vm_node}, stopped: starting"; call POST "/nodes/${vm_node}/qemu/${VMID}/status/start" "$vm_node"
  else echo "VM ${VMID} exists (${st}), skipping"; fi
  exit 0
fi

mode="$CLONE_TYPE"
tcfg="$(api GET "/nodes/${TEMPLATE_NODE}/qemu/${TEMPLATE_ID}/config" | jq -c '.data // {}')"
[[ "$(jq -r '.template // 0' <<<"$tcfg")" == 1 ]] || { echo "VM ${TEMPLATE_ID} on ${TEMPLATE_NODE} is not a template (or does not exist): $tcfg" >&2; exit 1; }
if [[ "$mode" == linked ]]; then
  tstore="$(jq -r '.scsi0 // empty | split(":")[0]' <<<"$tcfg")"
  if [[ "$tstore" != "$STORAGE" || "$TEMPLATE_NODE" != "$TARGET_NODE" ]]; then echo "note: linked clone needs the template disk on ${STORAGE} on ${TARGET_NODE} (is on '${tstore}' ${TEMPLATE_NODE}): full clone"; mode=full; fi
fi
echo "cloning (${mode})..."
clone_args=(--data-urlencode "newid=${VMID}" --data-urlencode "name=${NAME}" --data-urlencode "target=${TARGET_NODE}")
if [[ "$mode" == full ]]; then clone_args+=(--data-urlencode "full=1" --data-urlencode "storage=${STORAGE}"); else clone_args+=(--data-urlencode "full=0"); fi
call POST "/nodes/${TEMPLATE_NODE}/qemu/${TEMPLATE_ID}/clone" "$TEMPLATE_NODE" "${clone_args[@]}"

echo "configuring..."
sshkeys_enc="$(printf '%s\n' "$SSH_KEYS" | jq -sRr @uri)"   # Proxmox wants sshkeys URL-encoded inside the (already encoded) form value
call POST "/nodes/${TARGET_NODE}/qemu/${VMID}/config" "$TARGET_NODE" \
  --data-urlencode "net0=virtio,bridge=${BRIDGE}" \
  --data-urlencode "ipconfig0=ip=${IP}/${PREFIX},gw=${GATEWAY}" \
  --data-urlencode "nameserver=${NAMESERVER}" \
  ${SEARCHDOMAIN:+--data-urlencode "searchdomain=${SEARCHDOMAIN}"} \
  --data-urlencode "ciuser=${USERNAME}" \
  --data-urlencode "sshkeys=${sshkeys_enc}" \
  --data-urlencode "cores=${CORES}" \
  --data-urlencode "memory=${MEMORY_MIB}" \
  --data-urlencode "agent=enabled=1" \
  --data-urlencode "tags=${TAGS}"

cur="$(api GET "/nodes/${TARGET_NODE}/qemu/${VMID}/config" | jq -r '.data.scsi0 // "" | capture("size=(?<n>[0-9.]+)(?<u>[KMGT])") | (.n|tonumber) * ({"K":0.0009765625e-3,"M":0.0009765625,"G":1,"T":1024}[.u]) | floor' 2>/dev/null || true)"   # current size in GiB, whatever unit Proxmox reports
cur="${cur:-0}"
if (( DISK_GIB > cur )); then echo "resizing scsi0 ${cur}G -> ${DISK_GIB}G"; call PUT "/nodes/${TARGET_NODE}/qemu/${VMID}/resize" "$TARGET_NODE" --data-urlencode "disk=scsi0" --data-urlencode "size=${DISK_GIB}G"; fi

echo "starting..."
call POST "/nodes/${TARGET_NODE}/qemu/${VMID}/status/start" "$TARGET_NODE"
echo "done: VM ${VMID} '${NAME}' started on ${TARGET_NODE} (ssh ${USERNAME}@${IP})."
