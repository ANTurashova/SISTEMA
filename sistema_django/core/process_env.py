import os

BOT_SECRETS = {"TELEGRAM_BOT_TOKEN", "INTEGRATIONS_TOKEN", "POSTGRES_PASSWORD", "DJANGO_SECRET_KEY",
               "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}


def clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in BOT_SECRETS}
