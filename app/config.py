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

    dev_role: str = ""                   # hanya untuk pengembangan: paksa role admin | member | umum
    admin_username: str = "admin"
    admin_password: str = ""             # WAJIB diisi di .env sebelum dipakai
    secret_key: str = "ganti-dengan-teks-acak-panjang"
    member_username: str = "member"
    brand_name: str = "Ultrascan"

    default_tp_pct: float = 1.5
    track_days: int = 30


settings = Settings()
