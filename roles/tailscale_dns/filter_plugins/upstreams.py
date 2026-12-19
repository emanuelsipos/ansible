import ipaddress
import re


def tailscale_dns_upstreams(values, excluded_resolver_ips):
    excluded, seen, result = set(), set(), []
    for excluding, candidates in ((True, excluded_resolver_ips), (False, values)):
        for candidate in candidates:
            if not isinstance(candidate, str):
                continue
            base, separator, scope = candidate.partition("%")
            try:
                address = ipaddress.ip_address(base)
            except ValueError:
                continue
            if separator and (address.version != 6 or not re.fullmatch(r"[A-Za-z0-9_.-]+", scope)):
                continue
            identity = (address.ipv4_mapped or address) if address.version == 6 else address
            if excluding:
                excluded.add(identity)
                continue
            if identity.is_loopback or identity.is_unspecified or identity.is_multicast or identity in excluded:
                continue
            key = (identity, scope)
            if key not in seen:
                result.append(str(address) + separator + scope)
                seen.add(key)
    return result


class FilterModule:
    def filters(self):
        return {"tailscale_dns_upstreams": tailscale_dns_upstreams}
