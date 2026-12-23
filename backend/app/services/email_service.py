import logging
import smtplib

from email.message import EmailMessage
from email.utils import make_msgid
from app.core.config import settings

logger = logging.getLogger(__name__)

class EmailService:
    def __init__(self):
        self.smtp_server = settings.smtp_server
        self.smtp_port = settings.smtp_port
        self.email_user = settings.email_user
        self.email_password = settings.email_password

    @staticmethod
    def _normalize_recipients(recipients):

        if not recipients:
            return []

        if isinstance(recipients, str):
            recipients = [recipients]

        return [
            email.strip()
            for email in recipients
            if email and email.strip()
        ]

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

        if not self.email_user or not self.email_password:
            logger.error("Credenciales de correo no configuradas.")
            return False

        to_list = self._normalize_recipients(recipients)
        cc_list = self._normalize_recipients(cc)
        bcc_list = self._normalize_recipients(bcc)

        all_recipients = list(dict.fromkeys(
            to_list + cc_list + bcc_list
        ))

        if not all_recipients:
            logger.error("No se indicaron destinatarios.")
            return False

        if not subject or not subject.strip():
            logger.error("El asunto del correo está vacío.")
            return False

        if body is None:
            logger.error("El cuerpo del correo no puede ser None.")
            return False

        try:
            email = EmailMessage()

            email["From"] = self.email_user
            email["To"] = ", ".join(to_list)

            if cc_list:
                email["Cc"] = ", ".join(cc_list)

            if reply_to:
                email["Reply-To"] = reply_to

            email["Subject"] = subject

            email.set_content(body)

            if html_body:
                email.add_alternative(
                    html_body,
                    subtype="html"
                )

            # Evita exponer destinatarios BCC en las cabeceras.
            email["Message-ID"] = make_msgid()

            with smtplib.SMTP(
                self.smtp_server,
                self.smtp_port,
                timeout=20,
            ) as server:

                server.ehlo()
                server.starttls()
                server.ehlo()

                server.login(
                    self.email_user,
                    self.email_password,
                )

                server.send_message(
                    email,
                    to_addrs=all_recipients,
                )

            logger.info(
                "Correo enviado correctamente. Destinatarios: %s",
                len(all_recipients),
            )

            return True

        except (smtplib.SMTPException, OSError, ValueError) as error:
            logger.exception("Error enviando correo: %s", error)
            return False