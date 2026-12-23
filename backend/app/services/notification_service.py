import logging

from app.services.telegram_service import TelegramService
from app.services.email_service import EmailService

logger = logging.getLogger(__name__)

class NotificationService:

    def __init__(self):
        self.telegram = TelegramService()
        self.email = EmailService()

    def send_telegram(
        self,
        message: str,
        chat_id=None,
    ) -> bool:

        return self.telegram.send_message(
            message=message,
            chat_id=chat_id,
        )

    def send_email(
        self,
        subject: str,
        recipients,
        body: str,
        cc=None,
        bcc=None,
        html_body=None,
        reply_to=None,
    ) -> bool:

        return self.email.send_email(
            subject=subject,
            recipients=recipients,
            body=body,
            cc=cc,
            bcc=bcc,
            html_body=html_body,
            reply_to=reply_to,
        )

    def send_notification(
        self,
        message: str,
        channel: str = "telegram",
        subject: str = "Trading Bot - Notificación",
        recipients=None,
        cc=None,
        bcc=None,
        html_body=None,
        chat_id=None,
    ) -> dict:

        results = {}

        channel = channel.strip().lower()

        if channel in ("telegram", "all"):
            results["telegram"] = self.send_telegram(
                message=message,
                chat_id=chat_id,
            )

        if channel in ("email", "all"):
            results["email"] = self.send_email(
                subject=subject,
                recipients=recipients,
                body=message,
                cc=cc,
                bcc=bcc,
                html_body=html_body,
            )

        if channel not in ("telegram", "email", "all"):
            raise ValueError(
                f"Canal de notificación no soportado: {channel}"
            )

        return results

    def send_alert(
        self,
        title: str,
        message: str,
        channel: str = "all",
        recipients=None,
        chat_id=None,
    ) -> dict:

        content = f"🚨 {title}\n\n{message}"

        return self.send_notification(
            message=content,
            channel=channel,
            subject=title,
            recipients=recipients,
            chat_id=chat_id,
        )

    def send_trade_notification(
        self,
        symbol: str,
        operation: str,
        price: float,
        channel: str = "telegram",
        recipients=None,
        chat_id=None,
    ) -> dict:

        message = (
            "📊 NUEVA OPERACIÓN\n\n"
            f"Activo: {symbol}\n"
            f"Operación: {operation}\n"
            f"Precio: {price}"
        )

        return self.send_notification(
            message=message,
            channel=channel,
            subject=f"Operación de trading: {symbol}",
            recipients=recipients,
            chat_id=chat_id,
        )

# Instancia reutilizable del servicio
notification_service = NotificationService()