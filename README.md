# Ansible

Ansible playbooks and roles for managing Debian, Ubuntu, and Proxmox hosts.

Production inventory and credentials are managed in Semaphore and are not stored in this repository. [`hosts.example`](hosts.example) documents the inventory groups expected by the playbooks.

## Playbooks

- `all-hosts`: unattended upgrades on non-PVE hosts, log retention, zsh,
  Docker, host tuning, encrypted PVE host backups, PVE update policy, and
  staggered PVE ZFS scrubs, and explicit PVE ZFS snapshot retention
- `beszel`: Beszel agent installation and configuration
- `komodo`: Komodo periphery and server configuration
- `tailscale`: Tailscale installation and enrollment, with systemd-resolved DNS
  integration on Debian-family systemd hosts
- `pve-maintenance`: single-node, report-first PVE `apt-get dist-upgrade`
  maintenance; see its [runbook](playbooks/pve-maintenance/README.md)

Reusable roles live under [`roles/`](roles/), including journald retention, zsh,
sysctl configuration, zram, staggered PVE ZFS scrubs, explicit ZFS snapshot
policy, vzdump exclusions, and GitHub release downloads.

## Semaphore configuration

Attach one variable group to the templates that run these playbooks.

| Input | Variable group section | Used by |
| --- | --- | --- |
| `PUBLIC_DOMAIN` | Variables → Environment variables | `beszel`, `komodo` |
| `KOMODO_REGISTRY_USERNAME` | Variables → Environment variables | `komodo` |
| `KOMODO_CORE_API_KEY` | Secrets → Environment variables | `komodo` |
| `KOMODO_CORE_API_SECRET` | Secrets → Environment variables | `komodo` |
| `KOMODO_REGISTRY_TOKEN` | Secrets → Environment variables | `komodo` |
| `TAILSCALE_AUTHKEY` | Secrets → Environment variables | `tailscale` |
| `agent_public_key` | Variables → Extra variables | `beszel` |
| `komodo_core_public_key` | Variables → Extra variables | `komodo` |
| `pve_host_backup_*` public settings | Variables → Extra variables or inventory | `all-hosts` |
| `pve_host_backup_token_secret` | Secrets → Extra variables or inventory | `all-hosts` |
| `pve_host_backup_encryption_key` | Secrets → Extra variables or inventory | `all-hosts` |
| `pve_host_backup_encryption_passphrase` | Secrets → Extra variables or inventory | `all-hosts` |

`TAILSCALE_AUTHKEY` is optional. The `tailscale` play still installs, starts,
and configures Tailscale when it is absent, but skips the initial `tailscale up`.
On already-enrolled hosts, this keeps the existing node running without
requiring the auth key on every run.

The pinned third-party Tailscale role is skipped in Ansible check mode because
it parses command output from a command that check mode does not execute. The
resolver configuration remains previewable in check mode; normal runs execute
the complete Tailscale installation and configuration.

Production inventory is stored in Semaphore. The inventory must provide the
groups shown in [`hosts.example`](hosts.example); templates may limit runs to a
smaller host or group. It must also define `ansible_user` as an inventory
variable, either for all hosts or on each host. SSH identity belongs to the
inventory rather than repository policy:

```ini
[all:vars]
ansible_user=ansible
```

Each nested playbook directory links `group_vars` to the canonical repository
root directory. Semaphore installs static inventories beside the selected
playbook, so these links keep the same group variables available in Semaphore
and in local runs without maintaining duplicate variable files.

The `pve_host_backup` role is opt-in and fails closed when enabled without its
per-node PBS token, encryption key, repository, namespace, and fingerprint.
See [`roles/pve_host_backup/README.md`](roles/pve_host_backup/README.md) before
deploying it.

`pve_resource_scheduling` replaces Debian's all-pools periodic scrub execution
with one daily systemd timer that dynamically spaces pool-level ZFS scrubs for
configured PVE hosts. See
[`roles/pve_resource_scheduling/README.md`](roles/pve_resource_scheduling/README.md)
and keep the host-keyed `group_vars/pve.yml` calendar and cycle policy current.

`pve_zfs_snapshot_policy` applies reusable retention profiles to common and
host-specific datasets entirely from inventory variables. It uses explicit
opt-in snapshot properties and reports bounded prune candidates. Activation is
host-scoped: creation and scheduled pruning are enabled on reviewed host `io`,
while `europa` and unlisted hosts remain inactive. `prune_now` additionally
permits an immediate cleanup during the play when local pruning is enabled. See
[`roles/pve_zfs_snapshot_policy/README.md`](roles/pve_zfs_snapshot_policy/README.md).

The unattended-upgrades role is explicitly excluded from PVE inventory hosts.
PVE index refresh remains enabled without automatic package downloads or APT
autoclean, and the base APT install-mode timer is disabled. Use only the
controlled maintenance playbook for routine PVE updates. The current temporary
planned-singleton exception is limited to `io` while `europa` is physically
fenced; its report template needs no extra variables, and its unscheduled
execute template requires typed execution and fencing-acknowledgement variables.
The role never automates the transient manual `pvecm expected 1` quorum change,
rejects planned quorum-stack update plans, and requires inventory to return to
`strict_two_node` before `europa` rejoins. See the
[PVE maintenance runbook](playbooks/pve-maintenance/README.md).
The market survey found no mature third-party role that replaces this PVE-
specific safety policy, so the custom roles use official Ansible and PVE
building blocks without additional dependencies. See the [Proxmox package
repository and update documentation](https://pve.proxmox.com/pve-docs/pve-admin-guide.html#sysadmin_package_repositories).

For local use, copy `hosts.example` to `hosts`, replace the example hosts, install the requirements for the playbook being run, and provide the same variables through your preferred secret store.

```bash
ansible-galaxy collection install -r playbooks/all-hosts/requirements.yml
ansible-galaxy role install -r playbooks/all-hosts/requirements.yml
ansible-playbook -i hosts playbooks/all-hosts/playbook.yml
```

Install the hash-locked tools from `requirements-dev.txt`, then run
`pre-commit install` to apply available ansible-lint fixes before commits. CI
also opens an autofix PR when a push to `main` introduces fixable lint issues.

Renovate's `pip-compile` manager automatically updates direct dependencies,
regenerates pinned transitive dependencies and hashes, and performs lock-file
maintenance. Python and uv are pinned in `renovate.json5`; uv is also included in the
hash lock. To reproduce the lock locally on Linux x86_64 after installing `requirements-dev.txt`:

```bash
uv pip compile \
  --generate-hashes \
  --output-file=requirements-dev.txt \
  requirements-dev.in
```

## Networking

The optional `docker_uplink_gate` inventory group applies a host-side HTTPS
readiness gate before Docker starts. Its play runs before Docker installation,
and required host networking sysctls are applied before the Docker role starts
the daemon. Only add hosts whose normal DNS and uplink work independently of
their Docker containers. At least one configured URL must return HTTP `204`
over verified HTTPS using IPv4. Probes have fixed timeouts and retry indefinitely.
The host still boots while Docker waits. This does not monitor later outages
or prove Docker bridge egress, and existing live-restored containers are not
stopped. See the [role documentation](roles/docker_uplink_gate/README.md).

The gate role reloads systemd without restarting Docker. For a passive rollout
on already provisioned hosts, run only its `docker_uplink` tag. A full
`all-hosts` run retains the Docker installation role's existing service actions.
Production membership and any endpoint overrides belong in Semaphore inventory;
the checked-in inventory contains generic examples only.

The `tailscale` play targets the dedicated `tailscale` group. On Debian-family
systemd hosts, it enrolls Tailscale, then configures `systemd-resolved` and links
`/etc/resolv.conf` to the local stub resolver. The role queries published per-link
DNS with `resolvectl dns INTERFACE` on freshly discovered default IPv4/IPv6
uplinks, excluding Tailscale and bridge interfaces. Usable live DNS avoids a new
global snapshot; published settings are not proof of a current, valid DHCP lease.
For static hosts, `tailscale_dns_bootstrap_nameservers` and optionally
`tailscale_dns_bootstrap_search_domains` take priority and manage a persistent
global drop-in at `/etc/systemd/resolved.conf.d/tailscale-dns.conf`.
Without explicit settings or live uplink DNS, a new migration uses only safe
upstreams and search domains from the current `resolv.conf` as a temporary
bootstrap, excluding local/Tailscale resolvers and Tailscale search domains.
Historical DHCP lease files and existing global drop-ins are never migration
inputs. A stub/Quad100-only configuration fails before resolver or package
changes with instructions to set `tailscale_dns_bootstrap_nameservers`.
Automatic migration also refuses to overwrite an existing operator or explicit
drop-in without new inferred ownership. Explicit bootstrap variables authorize
intentional replacement with a backup; old global DNS is never a discovery input.
An already-migrated host retains its existing global drop-in if no live DNS is
available. Bootstrap cleanup requires a rerun after native per-link DNS appears:
new inferred files carry an ownership comment and are backed up to
`tailscale-dns.conf.bootstrap-backup` before removal. Query failures never
authorize cleanup. Legacy marker-owned files are retained unless
`tailscale_dns_remove_legacy_bootstrap: true` explicitly opts into the same
backup/removal; this acknowledges that older role versions could adopt an
existing file. Successful handover removes the legacy ownership marker so the
opt-in cannot apply to a future operator file. Explicit configurations and
unmarked operator files are not automatically removed or adopted. Removed global snapshots are not recreated on
later runs of an already-migrated host.
During a resolver migration, the role can stop `tailscaled` before changing
`/etc/resolv.conf` and start it after the systemd-resolved stub is active.
The `tailscale` group sets `tailscale_dns_restart_tailscaled` to `false`, so
hosts targeted by this play do not lose their Ansible connection during the
migration. Hosts with an independent control path can override this variable
in more specific inventory variables when the stop/start ordering is required.
The role also installs a `tailscaled.service` drop-in that starts
`systemd-resolved` first and restores the stub link before Tailscale starts,
keeping resolver ownership correct across service restarts and reboots.
Debian's existing `isc-dhcp-client` systemd-resolved exit hook owns subsequent
DHCPv4/DHCPv6 DNS updates; the role does not restart networking, renew DHCP, or
install a custom DNS daemon. RA-only DNS requires an existing native integration
that publishes per-link settings to resolved; this role adds no RA consumer.
Full DHCP lease and DNS-option withdrawal lifecycle qualification remains
separate from this migration behavior.

For Komodo hosts, IPv6 forwarding configures the first available interface in
this order: `komodo_ipv6_interface`, Ansible's default IPv6 interface, then its
default IPv4 interface. Set `komodo_ipv6_interface` when automatic detection is
not appropriate; it must name an interface present in Ansible's discovered
interface facts and contain only letters, digits, dots, underscores, or hyphens.

## License

[MIT](LICENSE)
