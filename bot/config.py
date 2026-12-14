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
    panel_inbound_id: int = 0
    panel_inbound_ids: str = ""
    support_username: str = "DskOfi"
    platega_merchant_id: str = ""
    platega_secret: str = ""
    platega_base_url: str = "https://api.payplatform.cc"
    banner_image_path: str = "assets/banner.png"

    @property
    def selected_panel_inbound_ids(self) -> list[int]:
        raw = self.panel_inbound_ids.strip()
        values = raw.split(",") if raw else ([str(self.panel_inbound_id)] if self.panel_inbound_id else [])
        result: list[int] = []
        for value in values:
            value = value.strip()
            if value.isdigit() and int(value) not in result:
                result.append(int(value))
        return result

    @property
    def admins(self) -> set[int]:
        result: set[int] = set()
        for value in self.admin_ids.split(","):
            value = value.strip()
            if value.isdigit():
                result.add(int(value))
        return result


settings = Settings()
