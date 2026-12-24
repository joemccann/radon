---
paths:
  - "scripts/model_gateway/**"
  - "cloud/scripts/{mac_model_gateway,model_clients,model_gateway_rollback,model_pacing,model_transport,check_model_transport,subscription_service_env}.py"
  - "cloud/services/radon-{model-gateway,subscription-tokens}*"
  - "cloud/services/radon-model-gateway*/**"
  - "docker/app/**"
  - "cloud/tests/*model*"
---

# Model gateway and pinned clients

Moved from `cloud/CLAUDE.md`. Loads when Claude opens a file listed above. Bare paths are relative to `cloud/`.

## Private model gateway

`radon-model-gateway.service` is the single production inference and provider
credential boundary. It exposes HTTP only through the private UID1000 socket
`/run/radon-model-gateway/gateway.sock`; no Caddy or public TCP route exists.
The management listener is `/run/radon-model-control/control.sock` (0700/0600).
Only the gateway, privileged API credential validation, and keeper/catalog jobs
receive it; refresh and candidate validation never use the inference socket.
An optional dedicated model-only SSH UID receives only allowlisted inference
operations, with a narrow numeric UID/GID pair and 0710/0660 inference access.
It never joins the radon group or sees the vault/control directories.
Bridge-isolated newsfeed and MarketDesk workers mount only the socket directory
read-only. Other app consumers and timer-owned host jobs use the same gateway
interfaces and fail closed rather than loading vendor credentials locally.

Only the gateway receives canonical provider grant directories, model API
keys and immutable image-owned CLIs. It gets the bounded subscription-vault
socket, never the store master key or application/research/broker data. Its
health/paging database token is the distinct subscription-keeper token.
`radon-subscription-tokens.timer` retains its thirty-minute cadence but its
oneshot only requests and polls a gateway-owned refresh job; native probes,
rotation and sealing execute inside the managed gateway image. Individual
revoked logins still require the existing provider consent process.

The `model-gateway` Docker target adds the production Chronos 2.3.0 and CPU
Torch 2.12.1 packages to the identical `runtime-deps` base, then copies
`scripts/` after that lock; the default Python image remains lean. The existing image check builds both targets on pull requests,
smokes optional package capability without fetching weights, and publishes a
third exact-SHA `radon-model-gateway` image on main. Admission, concurrent
prepull and protected rollback pruning cover all three image repositories.
Only the gateway writes its persistent model cache under the root-owned
`/var/lib/radon-private/model-gateway` anchor, mounted as
`/var/lib/radon/model-cache`; HF and FastEmbed use separate children.

The gateway starts before its consumers and has a bounded Unix-socket health
probe. The managed runtime supplies its status identity through gateway-only
`RADON_DEPLOY_SHA`, derived from the already-resolved, validated exact gateway
image reference. Caller/env-file values and a second checkout lookup cannot
replace that identity; mutable, digest-only or foreign image references refuse
before container launch. It participates in the normal exact-SHA deploy, restart, stability and
rollback contracts. CLI/model dependency upgrades remain pinned source changes,
image smokes and green CI; no mutable runtime auto-updater is introduced.
Preparatory cache-migration and CLI-export containers discard inherited
`NOTIFY_SOCKET`; only the foreground runtime's filtered notify proxy may
notify systemd. This prevents a completed preparation container from replacing
the service's main PID with its short-lived Podman conmon.
`model_clients.py` promotes the exact image's CLI payload and consumer-only
helpers atomically under `/opt/radon-model-clients/<SHA>`, with version/hash
receipts. When the deploying image id matches a donor SHA tag, both images
share a pulled `RepoDigests` entry for `ghcr.io/joemccann/radon-model-gateway`,
or both carry the same `radon.model-clients.payload-sha256` label, promotion
hardlinks those verified bytes instead of exporting. The repo digest is the
identity `image_matches_registry` already reads (`{{json .RepoDigests}}`),
never a caller argument. A present donor image with a different or missing
digest does not fall back to its receipt. The label is read
from default `image inspect` JSON (`Config.Labels`, top-level `Labels`,
and manifest `Annotations`). An empty `Config.Labels` map does not hide
the other two. A present malformed value, or two sources that disagree,
is a miss. Podman's Go template `index .Config.Labels` prints `<no value>`
for a label the JSON carries, so that template is not a donor. When prune
has removed the donor SHA tag, a verified receipt that stored that same
label at export is also a donor. A present donor image stays authoritative:
a missing or different live label does not fall back to the receipt. A miss, a missing label
or a corrupt donor exports. It does not execute host installers, provider
login, or image tools as root. The `current` selector retains its prior value
on failed validation.

The first two-image to three-image cutover preserves a root-only rollback
receipt under `/opt/radon-provision/model-gateway-cutover` before privileged
helpers change. It verifies the observed API/Next image SHA and installed
artifact bytes against the trusted previous Git commit. Recovery restores that
exact previous helper/runtime/fleet contract before running the old helper's
normal recovery, with a daemon reload before invoking that helper. Application
HEAD metadata is read as UID1000. The failed target must match root's pinned
main and no committed-release marker may exist; the independent control-plane
floor is preserved byte-for-byte even across rewritten history. The exact
root-owned sticky `root:1000` `/etc/radon` directory is temporarily sealed via
its pinned FD while artifacts are replaced, then its original `01770` mode is
restored. A private receipt-side `config-parent-mode.json` intent is fsynced
before chmod; kill/reboot retry validates exact directory identity before
restoring permissions. Only the successful fsynced restoration removes that
marker; its presence blocks receipt reuse or archival. A later capture first proves the previous release is serving and its
entire installed baseline still matches the receipt, then atomically archives
the completed attempt under a unique target-named root-private directory.
Pending receipts are never discarded. Legacy units absent from the old
manifest are retained only after exact previous-Git, owner and mode checks.
Other targets,
modified receipts, unrecognized paths and unverified source bytes are refused.

## Pinned operator clients

`deploy.sh` first runs `radon-app-runtime stage-model-clients <sha>` right after the exact-SHA pull, while the current release still serves. It exports (or reuse-clones) the target's Linux tree and Darwin bundle without moving `current`. `install-model-clients` then only selects a staged tree whose receipt `image_id` equals the image id inspected at that moment and whose Linux and Darwin receipts verify; any miss exports during restart as before. Staging is best-effort (no grant or a refusal only warns) and runs under the deploy lock, never from the prepull job, so it cannot race the fixed export container name. Before it, a changed gateway payload exported inside the `stop-clean` to `restart-managed` window and held app.radon.run on 502 for about 100 seconds (2026-11-11).

Before managed services start, `radon-app-runtime install-model-clients`
exports the exact gateway image's CLI payloads and Node runtime through a
network-disabled, unprivileged container. When the new exact SHA's local
image id matches another exact `radon-model-gateway:<40 hex>` tag (including
a `localhost/ghcr.io/...` name after prune removed the donor SHA tag) or a
verified Linux receipt that recorded that image id, both images share a
pulled gateway `RepoDigests` value, or both images carry the
same `radon.model-clients.payload-sha256` label, promotion copies those
immutable bytes, rewrites only the release SHA, re-checks every receipt hash,
and does not start the export container. The repo digest comes from
`image inspect --format '{{json .RepoDigests}}'` on the exact SHA tag
(localhost-prefixed only when the canonical name is absent), the same field
image admission already compares to the registry. A foreign name, a missing
digest, or a malformed list is a miss. A present donor image does not fall
back to a stored digest. Export and a successful reuse stamp the live digests
on the new receipt so a later pruned tag can match. That label comes from default
`image inspect` JSON (`Config.Labels`, top-level `Labels`, or manifest
`Annotations`), not a Go template. An empty `Config.Labels` map does not
hide the other two. A malformed value or a disagreement is a miss. If the donor SHA tag is gone, the
same match uses the payload hash stored on the donor receipt at export.
A present donor image does not fall back to that receipt. A different image
id without a matching payload label or stored hash, a missing or malformed
label on a donor image that is still present, or a receipt mismatch exports
exactly as before. A donor tag that inspect cannot see is the prune case
above, not this miss. Export writes the
image id and, when the image carries a valid payload label, that label onto
the new receipt so the next identical payload can reuse without the donor tag.
The payload label
hashes `docker/app/Dockerfile.python` too, so a base-image digest bump (the
exported `node` comes from it) never reuses old clients. The root-owned `model_clients.py`
installer admits bounded safe archive members, verifies pinned package metadata
and executable hashes, and atomically selects an immutable
`/opt/radon-model-clients/<release-SHA>` through `current`. Consumers use
`current/bin`; they never run a vendor installer or change the selected payload.
The manifest carries the exact release, provider versions and SHA256 evidence.
A refused export retains the previous client selector and fails deployment.

`radon-app-runtime check-model-space` is a fixed, read-only root action with
no caller paths, thresholds or environment bypass. Deployment checks it after
exact-image pulls, before creating a staged worktree and immediately before
teardown; a prestage refusal never falls through to a host build. It groups
fixed destinations by filesystem and uses `f_bavail`, not root-reserved free
blocks. Sequential CLI archive/tree peaks derive from pinned per-release bounds
(`LINUX_MAX_PAYLOAD_BYTES`/`LINUX_MAX_MEMBERS`/`LINUX_MAX_STREAM_BYTES`,
`DARWIN_MAX_EXPORT_BYTES`, ~25% over the observed release) that export and
extraction also enforce; app-images runs `scripts/ci/check_model_client_bounds.py`
on the exact built image so a bigger bundle fails CI. Pinned model-file
paths/sizes/digests are root-owned constants contract-tested against the image
manifest; files already present at their digest are not charged. Each
filesystem must also have sufficient `f_favail` for bounded members/cache
metadata; unknown or unbounded inode metadata refuses. The serving checkout
filesystem retains an explicit 1GiB/1024-inode operational and recovery margin.
A shared 4KiB filesystem requires 5352789888 writable bytes (+545128448 when
the model cache is absent) and 3209 inodes after pulls. This is admission
evidence, not a reservation against later writes. A client payload identical to
the selected release is hardlinked into the new SHA (receipt rewritten, never a
symlink); retention keeps the selected release plus the previous one.
Promotion repeats the check before allocation. Recovery instead uses
`recover-model-clients` to verify existing exact immutable Linux/helper and
Darwin bundle receipts/hashes and reselect the Linux payload without export or
payload copying; Darwin publication remains commit-only. Missing or corrupt
recovery bytes fail closed. Legacy two-image recovery remains unchanged.
Model-cache reference write/fsync/replace failures remove temporary refs,
retain the prior canonical ref and report only a safe errno name with exit78.

Optional prestage defers without worktree allocation or a prestage marker when
the old control plane lacks the exact read-only disk-check sudo grant. Normal
deployment remains mandatory after trusted control-plane sync; an available
checker refusing capacity returns78 and cannot become a fallback build.



### Root export and Mac model transport

The reviewed `model_transport.py` and `mac_model_gateway.py` payloads are part
of the fixed privileged control-plane manifest. The gateway image also embeds
locked Darwin arm64 native clients and only the four public transport helpers.
A native macOS CI job checks signatures and actual fake-provider tool traffic
before the existing image gate can publish the image. Root exports and hashes
these bytes as `/var/lib/radon-model-export/releases/<SHA>` using an unprivileged,
network-disabled image process. It selects the public `current` export only
for a successfully committed app deployment.

The exact committed SHA is fsynced under the root-only deploy state directory
before snapshot deletion. `verify-committed` accepts no arguments and reads
only this receipt; finalization retries never roll back a truly committed
release. See `docs/model-gateway.md` for initial root Mac installation, pinned
host-key authorization, private SSH/UDS routing and launchd verification.
The Mac service is not installed by a source change alone. Personal operator
credentials and SSH keys must remain untouched.
