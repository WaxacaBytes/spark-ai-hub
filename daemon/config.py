from pathlib import Path
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # The daemon's own bind port. Caddy sits in front on `public_port` and
    # proxies everything back here, so 9010 is an implementation detail --
    # except as the recovery door when the proxy itself is broken.
    port: int = 9010
    host: str = "0.0.0.0"

    # The one port the outside world sees: the Hub UI, its API, /v1, and every
    # app under /run/{slug}/. A Cloudflare Tunnel needs this origin and no
    # other. Set proxy_enabled=false to go back to the daemon serving :9000
    # itself, with apps unreachable (they no longer publish host ports).
    public_port: int = 9000
    proxy_enabled: bool = True
    base_dir: Path = Path(__file__).resolve().parent.parent
    registry_path: Path = Path(__file__).resolve().parent.parent / "registry" / "recipes"
    data_dir: Path = Path(__file__).resolve().parent.parent / "data"
    db_path: Path = Path(__file__).resolve().parent.parent / "data" / "spark-ai-hub.db"

    # ── Authentication ──
    # Set SPARK_AI_HUB_AUTH_ENABLED=false only for a Hub on a trusted LAN
    # that you are certain is not reachable from the internet.
    auth_enabled: bool = True
    session_cookie_name: str = "spark_ai_hub_session"
    session_ttl_days: int = 30
    # Terminating TLS elsewhere (Cloudflare Tunnel, Caddy, nginx) means the
    # daemon itself only ever sees plain HTTP. The Secure cookie flag is
    # therefore decided per request from X-Forwarded-Proto, so the same Hub
    # serves a hardened cookie through the tunnel and a working one over
    # http://<lan-ip>:9000. Set this to force Secure on in every case.
    force_secure_cookie: bool = False

    # ── Memory guard ──
    # When the memory free for new work (MemAvailable) falls below this many
    # GiB, the Hub stops one running app before the kernel starts killing
    # processes on its own. On 2026-12-09 the kernel took over at about 1.5 GiB
    # available, so a floor under that would never fire first.
    memory_guard_enabled: bool = True
    memory_guard_floor_gib: float = 2.0
    # How often to read MemAvailable, in seconds. Memory has fallen by about
    # 2 GB a second at worst while apps ran, so this has to be well under one.
    memory_guard_interval_s: float = 0.25

    model_config = {"env_prefix": "SPARK_AI_HUB_"}


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)
