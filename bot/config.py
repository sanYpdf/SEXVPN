from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: str = ""
    admin_ids: str = ""
    database_path: str = "data/bot.sqlite3"
    currency: str = "RUB"
    panel_enabled: bool = False
    panel_base_url: str = ""
    panel_api_token: str = ""
    support_username: str = "DskOfi"
    platega_merchant_id: str = ""
    platega_secret: str = ""
    platega_base_url: str = "https://api.payplatform.cc"
    banner_image_path: str = "assets/banner.png"

    @property
    def admins(self) -> set[int]:
        result: set[int] = set()
        for value in self.admin_ids.split(","):
            value = value.strip()
            if value.isdigit():
                result.add(int(value))
        return result


settings = Settings()
