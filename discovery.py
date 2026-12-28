"""LAN discovery and health confirmation for the Qanun manager server.

The UDP responder advertises only public metadata. Clients never trust that
reply directly: every candidate is confirmed with ``GET /health`` and must
return the same ``server_id`` and protocol version before it is selectable.
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import logging
import socket
import threading
import time
import uuid
from urllib.error import URLError
from urllib.parse import urlsplit

from http_transport import open_direct


PROTOCOL_VERSION = 1
APP_VERSION = "4.1.0"
DISCOVERY_PORT = 8766
DEFAULT_TCP_PORT = 8765
DISCOVERY_REQUEST_TYPE = "qanun.discover"
DISCOVERY_REPLY_TYPE = "qanun.server"
DEFAULT_DISCOVERY_TIMEOUT = 1.5
DEFAULT_PROBE_TIMEOUT = 0.6
MAX_SCAN_WORKERS = 32
MAX_SCAN_NETWORKS = 4


def _required_text(value, field, maximum=256):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > maximum:
        raise ValueError(f"{field} is invalid")
    return cleaned


def _db_label(value):
    label = _required_text(value, "db_label", 256)
    if "/" in label or "\\" in label or label in (".", ".."):
        raise ValueError("db_label must not be a filesystem path")
    return label


def _protocol(value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("protocol must be an integer")
    if value != PROTOCOL_VERSION:
        raise ValueError("unsupported protocol version")
    return value


def _port(value, field="port"):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError(f"{field} is invalid")
    return value


def _server_id(value):
    if not isinstance(value, str):
        raise ValueError("server_id is invalid")
    try:
        return str(uuid.UUID(value))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("server_id is invalid") from error


def _decode_json(data):
    """Decode a bounded UDP payload and require a JSON object."""
    if isinstance(data, (bytes, bytearray)):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ValueError("payload is not valid UTF-8") from error
    elif isinstance(data, str):
        text = data
    else:
        raise ValueError("payload must be bytes or text")
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    return payload


def build_request(protocol=PROTOCOL_VERSION):
    """Build the UDP discovery request payload."""
    _protocol(protocol)
    return json.dumps(
        {"type": DISCOVERY_REQUEST_TYPE, "protocol": protocol},
        separators=(",", ":"),
    ).encode("utf-8")


def parse_request(data):
    """Validate an incoming UDP discovery request."""
    payload = _decode_json(data)
    if payload.get("type") != DISCOVERY_REQUEST_TYPE:
        raise ValueError("not a discovery request")
    return {
        "type": DISCOVERY_REQUEST_TYPE,
        "protocol": _protocol(payload.get("protocol")),
    }


def build_reply(metadata):
    """Build a validated UDP discovery reply from server metadata."""
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")
    payload = {
        "type": DISCOVERY_REPLY_TYPE,
        "protocol": _protocol(metadata.get("protocol", PROTOCOL_VERSION)),
        "server_id": _server_id(metadata.get("server_id")),
        "display_name": _required_text(metadata.get("display_name"), "display_name"),
        "db_label": _db_label(metadata.get("db_label")),
        "tcp_port": _port(metadata.get("tcp_port"), "tcp_port"),
        "app_version": _required_text(
            metadata.get("app_version", APP_VERSION), "app_version", 64),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def parse_reply(data):
    """Validate and normalize a UDP discovery reply."""
    payload = _decode_json(data)
    if payload.get("type") != DISCOVERY_REPLY_TYPE:
        raise ValueError("not a discovery reply")
    return {
        "type": DISCOVERY_REPLY_TYPE,
        "protocol": _protocol(payload.get("protocol")),
        "server_id": _server_id(payload.get("server_id")),
        "display_name": _required_text(payload.get("display_name"), "display_name"),
        "db_label": _db_label(payload.get("db_label")),
        "tcp_port": _port(payload.get("tcp_port"), "tcp_port"),
        "app_version": _required_text(payload.get("app_version"), "app_version", 64),
    }


def _format_host_port(host, port):
    host = str(host)
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"{host}:{int(port)}"


def server_from_health(payload, host, port):
    """Validate a /health response and normalize it for the UI."""
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ValueError("invalid health response")
    protocol = _protocol(payload.get("protocol"))
    server_id = _server_id(payload.get("server_id"))
    display_name = _required_text(payload.get("display_name"), "display_name")
    db_label = _db_label(payload.get("db_label"))
    app_version = _required_text(
        payload.get("app_version", APP_VERSION), "app_version", 64)
    port = _port(int(port), "port")
    address = _format_host_port(host, port)
    return {
        "server_id": server_id,
        "display_name": display_name,
        "db_label": db_label,
        "host": str(host),
        "port": port,
        "tcp_port": port,
        "protocol": protocol,
        "app_version": app_version,
        "address": address,
        "url": f"http://{address}",
    }


def probe_health(host, port, timeout=DEFAULT_PROBE_TIMEOUT):
    """Return normalized metadata when ``/health`` confirms a Qanun server."""
    try:
        port = _port(int(port), "port")
        url = f"http://{_format_host_port(host, port)}/health"
        with open_direct(url, timeout=timeout) as response:
            payload = json.loads(response.read(65536).decode("utf-8"))
        return server_from_health(payload, host, port)
    except (OSError, TimeoutError, URLError, TypeError, ValueError):
        return None


def probe_last_server(url, server_id=None, timeout=DEFAULT_PROBE_TIMEOUT):
    """Probe the remembered server URL and optionally enforce its identity."""
    if not isinstance(url, str) or not url.strip():
        return None
    candidate = url.strip().rstrip("/")
    if not candidate.startswith(("http://", "https://")):
        candidate = "http://" + candidate
    try:
        parsed = urlsplit(candidate)
        host = parsed.hostname
        port = parsed.port or DEFAULT_TCP_PORT
    except ValueError:
        return None
    if not host:
        return None
    result = probe_health(host, port, timeout)
    if result is None:
        return None
    if server_id:
        try:
            expected = _server_id(str(server_id))
        except ValueError:
            return None
        if result["server_id"] != expected:
            return None
    return result


def confirm_candidate(candidate, timeout=DEFAULT_PROBE_TIMEOUT):
    """Confirm one UDP candidate against /health using its identity."""
    if not isinstance(candidate, dict):
        return None
    host = candidate.get("host")
    port = candidate.get("tcp_port", candidate.get("port"))
    try:
        expected_id = _server_id(candidate.get("server_id"))
        expected_protocol = _protocol(candidate.get("protocol"))
        port = _port(int(port), "tcp_port")
    except (TypeError, ValueError):
        return None
    if not host:
        return None
    health = probe_health(host, port, timeout)
    if health is None:
        return None
    if health["server_id"] != expected_id or health["protocol"] != expected_protocol:
        return None
    return health


def deduplicate_servers(servers):
    """Keep one entry per stable server_id, preserving the first occurrence."""
    unique = []
    seen = set()
    for server in servers:
        if not isinstance(server, dict):
            continue
        server_id = server.get("server_id")
        if not server_id or server_id in seen:
            continue
        seen.add(server_id)
        unique.append(server)
    return unique


def _interface_entries(interfaces=None):
    """Collect candidate IPv4 addresses from explicit input or local sockets."""
    if interfaces is None:
        addresses = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                address = info[4][0]
                if address not in addresses:
                    addresses.append(address)
        except OSError:
            pass
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("10.255.255.255", 1))
                address = sock.getsockname()[0]
                if address not in addresses:
                    addresses.append(address)
        except OSError:
            pass
        return addresses
    if isinstance(interfaces, str):
        return [interfaces]
    return list(interfaces)


def broadcast_addresses(interfaces=None):
    """Return global and per-interface private IPv4 broadcast addresses.

    ``interfaces`` may contain IP strings, ``(ip, prefix_or_mask)`` pairs, or
    CIDR strings. Without an explicit list, active host IPv4 addresses are
    discovered and each private address is treated as a bounded ``/24``.
    """
    addresses = {"255.255.255.255"}
    for entry in _interface_entries(interfaces):
        prefix = 24
        if isinstance(entry, (tuple, list)):
            raw_address = str(entry[0])
            if len(entry) > 1:
                prefix = entry[1]
        else:
            raw_address = str(entry)
            if "/" in raw_address:
                raw_address, prefix = raw_address.split("/", 1)
        try:
            address = ipaddress.IPv4Address(raw_address.strip())
        except ValueError:
            continue
        if not address.is_private or address.is_loopback:
            continue
        try:
            network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
        except ValueError:
            continue
        addresses.add(str(network.broadcast_address))
    return sorted(addresses)


def local_private_networks():
    """Return bounded private IPv4 ``/24`` networks for fallback scanning."""
    networks = []
    for raw_address in _interface_entries(None):
        try:
            address = ipaddress.IPv4Address(str(raw_address))
        except ValueError:
            continue
        if not address.is_private or address.is_loopback:
            continue
        network = ipaddress.IPv4Network(f"{address}/24", strict=False)
        if network not in networks:
            networks.append(network)
        if len(networks) >= MAX_SCAN_NETWORKS:
            break
    return networks


def scan_subnet(port=DEFAULT_TCP_PORT, timeout=DEFAULT_PROBE_TIMEOUT,
                max_workers=MAX_SCAN_WORKERS, networks=None):
    """Scan private IPv4 ``/24`` ranges for Qanun ``/health`` endpoints."""
    candidates = []
    source = local_private_networks() if networks is None else networks
    if isinstance(source, (str, ipaddress.IPv4Network)):
        source = [source]
    for raw_network in source:
        try:
            network = ipaddress.ip_network(str(raw_network), strict=False)
        except ValueError:
            continue
        if network.version != 4 or not network.is_private:
            continue
        hosts = list(network.hosts())
        if len(hosts) > 254:
            hosts = hosts[:254]
        candidates.extend((str(host), port) for host in hosts)
    if not candidates:
        return []

    def probe(task):
        return probe_health(task[0], task[1], timeout)

    results = []
    workers = max(1, min(int(max_workers), len(candidates)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(probe, candidates):
            if result is not None:
                results.append(result)
    return deduplicate_servers(results)


def _collect_udp_candidates(port, timeout, targets=None):
    """Send one discovery request and collect validated UDP replies."""
    if targets is None:
        target_hosts = ["127.0.0.1", *broadcast_addresses()]
    elif isinstance(targets, str):
        target_hosts = [targets]
    else:
        target_hosts = list(targets)
    if not target_hosts:
        return []

    request = build_request()
    candidates = []
    seen = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", 0))
        for target in target_hosts:
            if isinstance(target, (tuple, list)):
                target_host = str(target[0])
                try:
                    target_port = int(target[1]) if len(target) > 1 else int(port)
                except (TypeError, ValueError):
                    continue
            else:
                target_host = str(target)
                try:
                    target_port = int(port)
                except (TypeError, ValueError):
                    continue
            try:
                sock.sendto(request, (target_host, target_port))
            except OSError:
                continue
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(0.25, remaining))
            try:
                data, address = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                reply = parse_reply(data)
            except ValueError:
                continue
            candidate = dict(reply)
            # The UDP source address is more trustworthy than any address
            # embedded in the reply; health confirmation still verifies identity.
            candidate["host"] = address[0]
            key = (candidate["server_id"], address[0], candidate["tcp_port"])
            if key not in seen:
                seen.add(key)
                candidates.append(candidate)
    finally:
        sock.close()
    return candidates


def discover_servers(port=DISCOVERY_PORT, timeout=DEFAULT_DISCOVERY_TIMEOUT,
                     targets=None, tcp_port=DEFAULT_TCP_PORT,
                     scan_fallback=True, probe_timeout=DEFAULT_PROBE_TIMEOUT,
                     last_server_url=None, last_server_id=None,
                     max_workers=MAX_SCAN_WORKERS):
    """Discover, confirm, and deduplicate Qanun servers on the local network.

    UDP replies are untrusted hints. Every candidate must pass an HTTP
    ``/health`` check with the same server identity and protocol version.
    A remembered server is probed first, and a bounded private-subnet scan is
    used only when broadcast discovery finds nothing.
    """
    last = None
    if last_server_url:
        last = probe_last_server(last_server_url, last_server_id, probe_timeout)

    raw_candidates = _collect_udp_candidates(port, timeout, targets)
    confirmed = []
    if raw_candidates:
        workers = max(1, min(8, len(raw_candidates)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            confirmed = list(pool.map(
                lambda candidate: confirm_candidate(candidate, probe_timeout),
                raw_candidates,
            ))
    servers = [server for server in confirmed if server is not None]
    if last is not None:
        servers.insert(0, last)
    servers = deduplicate_servers(servers)

    if not servers and scan_fallback:
        # Broadcast is often blocked on guest/enterprise networks; probe only
        # private /24 ranges with a short timeout as a bounded fallback.
        servers = scan_subnet(port=tcp_port, timeout=probe_timeout,
                              max_workers=max_workers)
        if last is not None:
            servers.insert(0, last)
            servers = deduplicate_servers(servers)

    if last is not None:
        last_id = last["server_id"]
        servers.sort(key=lambda server: 0 if server["server_id"] == last_id else 1)
    return servers


class DiscoveryResponder:
    """Answer UDP discovery requests with public server metadata."""

    def __init__(self, metadata_provider, host="0.0.0.0", port=DISCOVERY_PORT):
        self.metadata_provider = metadata_provider
        self.host = host
        self.requested_port = port
        self.port = None
        self.sock = None
        self.thread = None
        self._stop = threading.Event()

    @property
    def is_running(self):
        return self.thread is not None and self.thread.is_alive()

    def _metadata(self):
        if callable(self.metadata_provider):
            metadata = self.metadata_provider()
        else:
            metadata = self.metadata_provider
        if not isinstance(metadata, dict):
            raise ValueError("metadata provider must return an object")
        return metadata

    def start(self):
        if self.is_running:
            return self
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((self.host, int(self.requested_port)))
            sock.settimeout(0.25)
        except Exception:
            # Never leave a half-open socket behind when the port is busy or
            # the interface address is invalid; HTTP service can still start.
            sock.close()
            raise
        self.sock = sock
        self.port = sock.getsockname()[1]
        self._stop.clear()
        self.thread = threading.Thread(
            target=self._serve, name="QanunDiscoveryResponder", daemon=True)
        self.thread.start()
        return self

    def _serve(self):
        while not self._stop.is_set():
            sock = self.sock
            if sock is None:
                break
            try:
                data, address = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                parse_request(data)
                reply = build_reply(self._metadata())
                sock.sendto(reply, address)
            except ValueError:
                continue
            except OSError:
                # A closed or failed socket cannot answer further requests.
                break
            except Exception:
                logging.debug("discovery reply failed", exc_info=True)

    def stop(self):
        self._stop.set()
        sock = self.sock
        self.sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self.thread is not None:
            self.thread.join(timeout=5)
            self.thread = None


__all__ = [
    "APP_VERSION", "DEFAULT_DISCOVERY_TIMEOUT", "DEFAULT_PROBE_TIMEOUT",
    "DEFAULT_TCP_PORT", "DISCOVERY_PORT", "DISCOVERY_REPLY_TYPE",
    "DISCOVERY_REQUEST_TYPE", "DiscoveryResponder", "PROTOCOL_VERSION",
    "broadcast_addresses", "build_reply", "build_request", "confirm_candidate",
    "deduplicate_servers", "discover_servers", "local_private_networks",
    "parse_reply", "parse_request", "probe_health", "probe_last_server",
    "scan_subnet", "server_from_health",
]
