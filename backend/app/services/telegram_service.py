import logging
import requests

from app.core.config import settings

logger = logging.getLogger(__name__)

class TelegramService:

    MAX_MESSAGE_LENGTH = 4096

    def __init__(self):
        self.token = settings.telegram_bot_token
        self.default_chat_id = settings.telegram_chat_id

        self.base_url = (
            f"https://api.telegram.org/bot{self.token}"
            if self.token else None
        )

        self.session = requests.Session()

    def _get_chat_id(self, chat_id=None):
        target = chat_id or self.default_chat_id

        if not target:
            raise ValueError("No se ha configurado el chat_id de Telegram.")

        return target

    def send_message(
        self,
        message: str,
        chat_id=None,
        parse_mode=None,
        disable_notification=False,
    ) -> bool:

        if not self.token:
            logger.error("Token de Telegram no configurado.")
            return False

        if not message or not message.strip():
            logger.error("El mensaje de Telegram está vacío.")
            return False

        message = f"👻 {settings.bot_name} | {message}"

        try:
            target = self._get_chat_id(chat_id)

            # Telegram permite hasta 4096 caracteres por mensaje.
            chunks = [
                message[i:i + self.MAX_MESSAGE_LENGTH]
                for i in range(0, len(message), self.MAX_MESSAGE_LENGTH)
            ]

            for chunk in chunks:
                payload = {
                    "chat_id": target,
                    "text": chunk,
                    "disable_notification": disable_notification,
                }

                if parse_mode:
                    payload["parse_mode"] = parse_mode

                response = self.session.post(
                    f"{self.base_url}/sendMessage",
                    json=payload,
                    timeout=10,
                )

                response.raise_for_status()

                result = response.json()

                if not result.get("ok"):
                    raise RuntimeError(
                        result.get("description", "Error de Telegram")
                    )

            logger.info("Mensaje enviado correctamente a Telegram.")
            return True

        except (requests.RequestException, ValueError, RuntimeError) as error:
            # El texto del error puede incluir la URL con el token del bot.
            logger.error(
                "Error enviando mensaje a Telegram: %s", type(error).__name__
            )
            return False

    def send_alert(
        self,
        title: str,
        message: str,
        chat_id=None,
    ) -> bool:

        content = f"🚨 {title}\n\n{message}"

        return self.send_message(
            message=content,
            chat_id=chat_id,
        )

    def send_trade_notification(
        self,
        symbol: str,
        operation: str,
        price: float,
        chat_id=None,
    ) -> bool:

        message = (
            "📊 NUEVA OPERACIÓN\n\n"
            f"Activo: {symbol}\n"
            f"Operación: {operation}\n"
            f"Precio: {price}"
        )

        return self.send_message(
            message=message,
            chat_id=chat_id,
        )

    def close(self):
        self.session.close()