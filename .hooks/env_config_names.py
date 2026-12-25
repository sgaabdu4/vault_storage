"""The environment names of HE-ENV-CONFIG; this file imports nothing, so the command hook can load it at no cost."""

ENV_DIR = "environments"
PRODUCTION = "production"
PRODUCTION_DOTENVS = frozenset({f".env.{PRODUCTION}", ".env.prod"})
PRODUCTION_SETTINGS = frozenset(
    {*PRODUCTION_DOTENVS, *(f"{name}.local" for name in PRODUCTION_DOTENVS)}
)
PRODUCTION_JSON = f"{ENV_DIR}/{PRODUCTION}.json"
