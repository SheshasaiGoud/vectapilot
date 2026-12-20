"""The cache's per-business configuration and startup refusals (M9 PR 7; O14, D10 (a), D11 (a)).

**Per-business files** (rule 9): `<cache_config_dir>/businesses/<business_id>.json`, each
`{"business_id": "...", "response_cache": "off" | "on"}` (`CacheBusinessFile`, extra keys
refused, `off` by default). No folder, or no file, means off. A README and dot-files are skipped;
anything else is refused, as the widget folder's loader does.

**`on` is refused at startup** (`load_cache_dir`, `CacheConfigError`) for a business whose type
is a health type, unknown or unresolved (G4). The type is resolved as W11 resolves it
(`agent/profiles.py`): the corpus manifest's type (`VECTAPILOT_CORPUS_DIR`, required for `on`)
together with every type the business's other configuration names (tools.json, the extraction
business file: `create_app`'s `served`), and it is a health business if any of them is a health
type. `off` needs no type.

**The cache's Redis is never the limiter's** (zara Z11, sofia 7; `require_cache_url`): with any
business `on`, startup refuses when `cache_redis_url` is missing or names the same server as
`redis_url` (host and port, or the same socket path), whatever the logical database: the cache's
`allkeys-lru` policy is per server, so on a shared server eviction could drop a budget or a rate
window [proposal: stricter than the plan's "host, port and database"]. Hosts are compared in one
spelling (`_host`): lower case, no trailing dot, every loopback or unspecified address and
`localhost` as one host, IPv4-mapped IPv6 unwrapped. A name that resolves to the same server (a
DNS alias, the container's address, a proxy) is not visible in a URL: the `run_id` check below
catches it. These checks live here and in `create_app`, never in `Settings` validators, which
the MCP server and every CLI also build (leo 12).

**At startup, with any business `on`** (`open_store`, in the lifespan), the cache's server is
asked for `maxmemory` and `maxmemory-policy` within `cache_timeout_seconds`: `maxmemory 0` or
`noeviction` stops startup. Then both servers are asked for `INFO server`'s `run_id` within the
same bound (`same_server`) [proposal, zara review 1 (b)]: equal ids are the limiter's server
under another name, and stop startup. A server that cannot be asked (down, slow, CONFIG or INFO
disabled, no `run_id`; the limiter's included) is a `cache_store` warning and **no store**
(`app.state.response_cache` is None): the cache fails open, and a server whose policy and
identity were never seen is never used [proposal]. Both checks run once, at startup.

**No gateway holds a cache in M9** (D10 (a), O6: `build_gateway` and `BudgetedGateway` are
fenced). `require_uncached` is `create_app`'s startup assertion, made after the store is built:
`gateway` (M3's unguarded `/v1/answer`, also the unguarded agent's answers), `agent_gateway`
(agent steps, which propose writes, and the router fallback) and `extraction_gateway` may never
hold one; `answer_route_gateway` and `agent_answer_gateway` may only when named in its
`cacheable` argument, which is empty in M9 (leo, noah: all five are asserted).
"""

from collections.abc import Callable, Collection, Mapping
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from socket import inet_aton
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from vectapilot_api.agent.profiles import AgentConfigError, corpus_business_type
from vectapilot_api.cache.store import (
    AllowSet,
    CacheConfigError,
    CacheOp,
    RedisResponseCache,
    same_server,
    server_problem,
    warn,
)
from vectapilot_api.db import InvalidBusinessId, parse_business_id
from vectapilot_api.gateway.gateway import LLMGateway
from vectapilot_api.gateway.types import BusinessId
from vectapilot_api.guards.config import describe_validation_error
from vectapilot_api.intents.policy import BusinessType
from vectapilot_api.transport import redis_host

if TYPE_CHECKING:
    from redis.asyncio import Redis

    from vectapilot_api.config import Settings

BUSINESSES: Final = "businesses"
README: Final = "README.md"
JSON_SUFFIX: Final = ".json"
MAX_FILE_BYTES: Final = 16 * 1024
"""A bound, not a measurement: a cache file is two keys."""

CACHEABLE_GATEWAYS: Final = frozenset({"answer_route_gateway", "agent_answer_gateway"})
"""The only gateway instances that may ever receive the store (O14): the guarded answer-only
ones, and only when `require_uncached` is told so (none in M9). `agent_answer_gateway` (rag
answers inside an agent turn) only after `answer_route_gateway`'s evidence (plan 8b, leo 3)."""
NEVER_CACHED: Final = frozenset({"gateway", "agent_gateway", "extraction_gateway"})
"""M3's unguarded answers, agent steps and the router fallback, and extraction (O14, E11)."""

CACHE_URL_MISSING: Final = (
    "cache_redis_url (VECTAPILOT_CACHE_REDIS_URL) is required when a business has"
    " response_cache 'on'"
)
CACHE_URL_IS_LIMITER: Final = (
    "cache_redis_url (VECTAPILOT_CACHE_REDIS_URL) names the limiter's Redis server (redis_url):"
    " the cache needs its own server (redis-cache), or eviction could drop a budget"
)
CACHE_SERVER_IS_LIMITER: Final = (
    "cache_redis_url (VECTAPILOT_CACHE_REDIS_URL) reaches the limiter's Redis server (the same"
    " run_id): the cache needs its own server (redis-cache), or eviction could drop a budget"
)
GATEWAY_HOLDS_CACHE: Final = (
    "the {name} gateway holds a response cache it was not given on purpose (O14, D10 (a))"
)
GATEWAY_UNKNOWN: Final = "the {name} gateway is not one create_app builds"
GATEWAY_NEVER_CACHEABLE: Final = "the {name} gateway may never be given a response cache (O14)"
LOOPBACK_HOSTS: Final = frozenset({"localhost"})
"""The loopback name; loopback and unspecified addresses are folded by `ipaddress`."""
LOOPBACK: Final = "loopback"
DEFAULT_PORT: Final = 6379


class CacheBusinessFile(BaseModel):
    """One business's cache file (module docstring)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    business_id: BusinessId
    response_cache: Literal["off", "on"] = "off"


def _read(path: Path, where: str) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        raise CacheConfigError(f"{where} cannot be read") from None
    if len(data) > MAX_FILE_BYTES:
        raise CacheConfigError(f"{where} is larger than {MAX_FILE_BYTES} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise CacheConfigError(f"{where} is not UTF-8") from None


def parse_cache_file(text: str, where: str) -> CacheBusinessFile:
    try:
        return CacheBusinessFile.model_validate_json(text)
    except ValidationError as error:
        detail = describe_validation_error(error)
    raise CacheConfigError(f"{where} is not a valid cache file: {detail}")


def read_cache_files(directory: Path) -> Mapping[BusinessId, CacheBusinessFile]:
    """Every business file in the folder, validated (module docstring)."""
    if not directory.is_dir():
        raise CacheConfigError(
            "the cache configuration folder (VECTAPILOT_CACHE_CONFIG_DIR) is missing"
        )
    for entry in sorted(directory.iterdir()):
        if entry.name.startswith(".") or (entry.name == README and entry.is_file()):
            continue
        if entry.name != BUSINESSES or not entry.is_dir():
            raise CacheConfigError(
                f"unexpected entry {entry.name!r} in the cache configuration folder"
            )
    folder = directory / BUSINESSES
    if not folder.is_dir():
        raise CacheConfigError(f"the cache configuration folder has no {BUSINESSES} folder")
    found: dict[BusinessId, CacheBusinessFile] = {}
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        if not entry.is_file() or entry.suffix != JSON_SUFFIX:
            raise CacheConfigError(f"unexpected entry {entry.name!r} in {BUSINESSES}/")
        where = f"{BUSINESSES}/{entry.name}"
        try:
            business_id = parse_business_id(entry.stem)
        except InvalidBusinessId:
            raise CacheConfigError(f"{where}: the file is not named after a business id") from None
        file = parse_cache_file(_read(entry, where), where)
        if file.business_id != business_id:
            raise CacheConfigError(f"{where} names a different business_id")
        found[business_id] = file
    return MappingProxyType(found)


def resolve_allow_set(
    files: Mapping[BusinessId, CacheBusinessFile],
    corpus_dir: Path | None,
    configured: Mapping[str, Collection[BusinessType]],
) -> AllowSet:
    """The allow-set of the businesses whose file says `on`, each resolved to every type its
    configuration names (module docstring); `CacheConfigError` for a health, unknown or
    unresolved type."""
    types: dict[BusinessId, set[BusinessType]] = {}
    for business_id, file in files.items():
        if file.response_cache != "on":
            continue
        if corpus_dir is None:
            raise CacheConfigError(
                f"{business_id}: response_cache 'on' needs corpus_dir (VECTAPILOT_CORPUS_DIR) to"
                " resolve its business type"
            )
        try:
            corpus_type = corpus_business_type(corpus_dir, business_id)
        except AgentConfigError as error:
            raise CacheConfigError(
                f"{business_id}: response_cache 'on' needs a resolved business type ({error})"
            ) from None
        types[business_id] = {corpus_type, *configured.get(business_id, ())}
    try:
        return AllowSet.of(types)
    except CacheConfigError as error:
        raise CacheConfigError(f"response_cache 'on' refused: {error}") from None


def load_cache_dir(
    directory: Path | None,
    corpus_dir: Path | None,
    configured: Mapping[str, Collection[BusinessType]],
) -> AllowSet:
    """`create_app`'s entry: the folder (if any) read and resolved; empty without one."""
    if directory is None:
        return AllowSet()
    return resolve_allow_set(read_cache_files(directory), corpus_dir, configured)


def _address(host: str) -> IPv4Address | IPv6Address | None:
    """`host` as an IP address, in any spelling the resolver accepts for one (`127.1` and
    `2130706433` included, through `inet_aton`), an IPv4-mapped IPv6 address unwrapped; None for
    a name. Parsing only: nothing is resolved or connected."""
    try:
        address = ip_address(host)
    except ValueError:
        try:
            address = IPv4Address(inet_aton(host))
        except OSError:
            return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _host(raw: str) -> str:
    """One spelling per host (zara, PR 7 review 1 (a)): lower case and without a trailing dot
    (`redis.` is `redis`); `loopback` for the loopback names and every loopback or unspecified
    address (`127.0.0.0/8`, `::1`, `0.0.0.0`, `::`, `::ffff:127.0.0.1`); any other address in its
    canonical form. The folds are meant to refuse more (two spellings of one server compare
    equal), but only where they read a spelling as the resolver does: `inet_aton` reads
    `0177.0.0.1` as 127.0.0.1, this Mac's `getaddrinfo` as 177.0.0.1 (zara's and diego's
    measurement, 2026-12-18), so `redis://0177.0.0.1` folds to `loopback`, compares unequal with
    `redis://177.0.0.1` and reaches the same server there. The startup `run_id` check
    (`same_server`) is what catches such a pair. The local-host rule's allowlist folds none of
    this (`transport`'s docstring, M10 ledger N14)."""
    host = raw.lower().removesuffix(".")
    if host in LOOPBACK_HOSTS:
        return LOOPBACK
    address = _address(host)
    if address is None:
        return host
    if address.is_loopback or address.is_unspecified:
        return LOOPBACK
    return str(address)


def redis_server(url: str) -> tuple[str, ...]:
    """The server a Redis URL names, read as redis-py's `parse_url` reads it: `("tcp", host,
    port)` for `redis://` and `rediss://`, the host as `transport.redis_host` reads it (the one
    reading the local-host rule shares, M10 ledger N14) in one spelling (`_host`) and port 6379
    by default, or `("unix", path)` for `unix://`. The logical database (path or `?db=`) is left
    out on purpose (module docstring). `ValueError` for any other URL."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "unix":
        return ("unix", unquote(parts.path))
    if scheme not in {"redis", "rediss"}:
        raise ValueError("not a Redis URL")
    host = _host(redis_host(url))
    port = parts.port or DEFAULT_PORT
    return ("tcp", host, str(port))


def require_cache_url(settings: "Settings", allow: AllowSet) -> None:
    """With any business allowed: a cache URL that names another server than the limiter's. The
    URLs are unwrapped only inside this function and never printed."""
    if not allow:
        return
    if settings.cache_redis_url is None:
        raise CacheConfigError(CACHE_URL_MISSING)
    cache_url = str(settings.cache_redis_url.get_secret_value())
    limiter_url = str(settings.redis_url.get_secret_value())
    try:
        same = redis_server(cache_url) == redis_server(limiter_url)
    except ValueError:  # redis-py refuses the URL; never print it
        raise CacheConfigError(
            "cache_redis_url or redis_url is not a Redis URL redis-py reads"
        ) from None
    if same:
        raise CacheConfigError(CACHE_URL_IS_LIMITER)


def gateway_cache(gateway: LLMGateway) -> object | None:
    """The response cache a gateway was built with (`LLMGateway._cache`). Read from the
    instance's own attributes, so a rename in `gateway/` (fenced in M9) fails this loudly
    instead of passing."""
    attributes = vars(gateway)
    if "_cache" not in attributes:
        raise RuntimeError("LLMGateway no longer keeps its cache as _cache: update this check")
    cache: object | None = attributes["_cache"]
    return cache


def require_uncached(
    gateways: Mapping[str, LLMGateway | None], *, cacheable: frozenset[str] = frozenset()
) -> None:
    """`create_app`'s startup assertion (O14, D10 (a)): every gateway not named in `cacheable`
    holds no cache. `cacheable` may only name `CACHEABLE_GATEWAYS`, and is empty in M9 (all five
    asserted, leo and noah, PR 7 review); a later PR names a gateway on purpose, in a reviewed
    diff. A name outside both sets is refused: a new gateway is classified on purpose."""
    if refused := cacheable - CACHEABLE_GATEWAYS:
        raise RuntimeError(GATEWAY_NEVER_CACHEABLE.format(name=min(refused)))
    for name, gateway in gateways.items():
        if name not in NEVER_CACHED and name not in CACHEABLE_GATEWAYS:
            raise RuntimeError(GATEWAY_UNKNOWN.format(name=name))
        if name not in cacheable and gateway is not None and gateway_cache(gateway) is not None:
            raise RuntimeError(GATEWAY_HOLDS_CACHE.format(name=name))


def connect_cache(url: str, timeout_s: float) -> "Redis":
    """A lazy client on the cache's Redis; every socket operation bounded too."""
    from redis.asyncio import Redis

    client: Redis = Redis.from_url(url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s)
    return client


async def open_store(
    settings: "Settings",
    allow: AllowSet,
    *,
    limiter: "Redis",
    connect: Callable[[str, float], "Redis"] | None = None,
) -> RedisResponseCache | None:
    """The store for an allowed set, after the server's policy check and the `run_id` check
    against `limiter`, the limiter's client (module docstring); None when nothing is allowed or
    either server cannot be asked. Raises `CacheConfigError` for a server that may not hold the
    cache. Never closes `limiter`."""
    if not allow:
        return None
    if settings.cache_redis_url is None:  # require_cache_url refused this in create_app
        raise CacheConfigError(CACHE_URL_MISSING)
    url = str(settings.cache_redis_url.get_secret_value())
    timeout_s = settings.cache_timeout_seconds
    client = (connect or connect_cache)(url, timeout_s)
    try:
        problem = await server_problem(client, timeout_s)
        if problem is None and await same_server(client, limiter, timeout_s):
            problem = CACHE_SERVER_IS_LIMITER
    except Exception as error:  # unreachable, slow, CONFIG or INFO refused: no store (fails open)
        warn(CacheOp.VERIFY, None, error)
        await client.aclose()
        return None
    if problem is not None:
        await client.aclose()
        raise CacheConfigError(problem)
    return RedisResponseCache(
        client,
        allow=allow,
        ttl_s=settings.cache_ttl_seconds,
        timeout_s=settings.cache_timeout_seconds,
        namespace_version=settings.cache_namespace_version,
    )
