# Docker uplink gate

Installs a host-side HTTPS gate for `docker.service` on Debian with systemd.
Docker must be installed separately. This role installs `curl` and
`ca-certificates`, the root-owned `/usr/local/sbin/docker-uplink-wait` helper,
`docker-uplink.service`, and the Docker drop-in `20-internet-uplink.conf`.
It reloads systemd before returning, but never enables, starts, stops, or
restarts either service. Applying it does not interrupt an already running
Docker daemon.

The static oneshot service has no `RemainAfterExit`: successful completion
normally leaves it inactive, so every subsequent Docker start checks again,
including restarts and socket activation. `PartOf=docker.service` cancels a
waiting gate when Docker is stopped. The default systemd control-group kill
behavior also terminates an in-flight probe or sleep. There is no overall wait
deadline and no background monitor after Docker starts. Docker start-limit
policy is unchanged.

The only role variable is `docker_uplink_gate_endpoints`: a nonempty list of
HTTPS URLs without credentials, whitespace, or fragments. Its defaults are:

```yaml
docker_uplink_gate_endpoints:
  - https://connectivitycheck.gstatic.com/generate_204
  - https://cp.cloudflare.com/generate_204
```

Each round probes endpoints in order and stops at the first successful curl
exit with exactly status `204`. The fixed policy uses `/usr/bin/curl -q`, IPv4,
a 3-second connection timeout, a 7-second total timeout per endpoint, and a
5-second sleep between failed rounds. Only HTTPS is allowed; URL globbing,
curl configuration files, and proxies are bypassed. Redirects are not followed
and TLS verification stays on. This checks reachability of those endpoints,
not every possible internet destination.

Journal output includes the first failed round, every twelfth failed round
after that, and success. The service uses `NoNewPrivileges`, `PrivateTmp`,
`ProtectHome`, and `ProtectSystem` without a private network namespace.

## Deployment

Add only the intended Docker hosts to the `docker_uplink_gate` group in the
external Semaphore inventory. The `all-hosts` playbook installs the gate before
the Docker role can install or start Docker; host networking sysctls are also
applied before that role. DNS, clock synchronization, and internet access must
not depend on containers whose startup is gated. HTTPS also requires a valid
system clock and trusted CA certificates.

For an already provisioned host, preview and install only this role with:

```sh
ansible-playbook -i hosts playbooks/all-hosts/playbook.yml \
  --limit docker_uplink_gate --tags docker_uplink --check --diff
ansible-playbook -i hosts playbooks/all-hosts/playbook.yml \
  --limit docker_uplink_gate --tags docker_uplink
```

This does not restart a running Docker daemon. The dependency applies to its
next start. Running the full playbook retains the Docker installation role's
existing start/restart behavior. Fresh provisioning still requires package
repository access and usable APT package indexes before the helper can be
installed. Bootstrap a new host's package metadata before a targeted run; the
role does not force an APT refresh on an already provisioned host.
Use a full or `komodo`-tagged run for fresh provisioning; `--tags docker` alone
does not select the host networking sysctls.

During an approved maintenance window, test a cold boot or a stopped dummy
daemon with unavailable probe endpoints. Docker must not execute until an
endpoint recovers; the wait should resume automatically without another start
command. Check the gate with `journalctl -u docker-uplink.service` and
`systemctl list-jobs`. A successful oneshot normally appears **inactive**, not
failed. Do not start or restart the gate as a diagnostic: its dependencies can
affect Docker. Existing live-restored containers can keep running while a
daemon restart waits, and host HTTPS success does not establish bridge/NAT,
container DNS, or application readiness.

For rollback, remove the host from the opt-in inventory group and remove
`/etc/systemd/system/docker.service.d/20-internet-uplink.conf`, then run
`systemctl daemon-reload`. Removing group membership alone does not remove
already installed files. Remove the static gate unit and helper once no start
job is waiting on them. Do not stop the gate while Docker requires it; perform
rollback of a pending start under an explicit maintenance procedure.

## Tests

From the repository root, using the installed Ansible development environment:

```sh
python3 -m unittest discover -s roles/docker_uplink_gate/tests -p 'test_helper.py' -v
```

Local tests check the rendered fixed policy before substituting a fixture curl
and a short sleep; they never probe the internet. The Molecule scenario follows
the repository's pinned Debian/systemd container pattern. It converges and
checks idempotence with role defaults, then replaces curl with the fixture only
in the disposable dummy-Docker container for verification. It uses a dummy
Docker service/socket, not dockerd, and checks service lifecycle, socket
activation, cancellation, failure recovery, and start limiting:

```sh
cd roles/docker_uplink_gate
ANSIBLE_ROLES_PATH="$(realpath ..)" molecule test -s default
```

Containers are only test targets; the installed helper belongs on the host,
not inside application containers.
