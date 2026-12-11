from pathlib import Path

path = Path("/app/egress_broker.py")
text = path.read_text()

marker = 'ALLOW_INTERNAL = os.environ.get("CRAWL4AI_ALLOW_INTERNAL_URLS", "false").lower() == "true"\n'
insert = marker + '''
# Clash TUN in fake-ip mode resolves public domains into 198.18.0.0/15.
# Keep normal SSRF protection, but allow that synthetic range when it came
# from resolving a hostname. Literal 198.18.x.x URLs remain blocked.
ALLOW_CLASH_FAKEIP = os.environ.get("CRAWL4AI_ALLOW_CLASH_FAKEIP", "true").lower() == "true"
_CLASH_FAKEIP = ipaddress.ip_network("198.18.0.0/15")


def _host_is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _is_clash_fake_ip(ip_str: str) -> bool:
    try:
        return ipaddress.ip_address(ip_str) in _CLASH_FAKEIP
    except ValueError:
        return False


def _forbidden_for_host(host: str, ip_str: str) -> bool:
    if (
        ALLOW_CLASH_FAKEIP
        and not _host_is_ip_literal(host)
        and _is_clash_fake_ip(ip_str)
    ):
        return False
    return is_forbidden_ip(ip_str)
'''

if "ALLOW_CLASH_FAKEIP" not in text:
    if marker not in text:
        raise SystemExit("Could not find ALLOW_INTERNAL marker in egress_broker.py")
    text = text.replace(marker, insert, 1)

text = text.replace(
    "        if is_forbidden_ip(sockaddr[0]):\n            raise EgressBlocked()\n",
    "        if _forbidden_for_host(host, sockaddr[0]):\n            raise EgressBlocked()\n",
)
text = text.replace(
    "        if is_forbidden_ip(sockaddr[0]):\n            # Reject the host outright if ANY of its records is internal.\n            raise EgressBlocked()\n",
    "        if _forbidden_for_host(host, sockaddr[0]):\n            # Reject the host outright if ANY of its records is internal.\n            raise EgressBlocked()\n",
)

path.write_text(text)
