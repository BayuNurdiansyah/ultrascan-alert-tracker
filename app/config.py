from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///data/ultrascan.sqlite3"

    # Telegram (my.telegram.org)
    tg_api_id: int = 0
    tg_api_hash: str = ""
    tg_session_dir: str = "data/sessions"

    # AI
    ai_provider: str = "gemini"          # gemini | openai
    ai_api_key: str = ""
    ai_model: str = ""

    dev_role: str = "umum"               # sementara sebelum modul login: admin | member | umum
    brand_name: str = "Ultrascan"

    default_tp_pct: float = 1.5
    track_days: int = 30


settings = Settings()
