# Servicios de Notificaciones – Trading Bot

## 1. Descripción

El módulo `services` centraliza los servicios de comunicación externa del proyecto. Permite enviar notificaciones mediante Telegram y correo electrónico (SMTP), evitando repetir código de conexión y autenticación en los diferentes módulos de la aplicación.

Los servicios disponibles son:

| Servicio | Archivo | Funcionalidad |
|---|---|---|
| Telegram | `telegram_service.py` | Envío de mensajes a grupos, canales y chats privados. |
| Email | `email_service.py` | Envío de correos con destinatarios, CC, BCC y HTML. |
| Notificaciones | `notification_service.py` | Coordinación de los diferentes canales de comunicación. |

## 2. Estructura


app/
├── core/
│   └── config.py
│
├── services/
│   ├── __init__.py
│   ├── telegram_service.py
│   ├── email_service.py
│   └── notification_service.py


## 3. Configuración inicial

Antes de utilizar los servicios, configura las variables en `backend/.env` (puedes partir de `backend/.env.example`).

Los endpoints HTTP de notificaciones requieren el encabezado `X-API-Key`. Su valor debe coincidir con `NOTIFICATIONS_API_KEY`.

NOTIFICATIONS_API_KEY=una_clave_aleatoria_larga

### Variables de Telegram

env
TELEGRAM_BOT_TOKEN=tu_token_del_bot
TELEGRAM_CHAT_ID=-1001234567890


**Requisitos:**
- Crear un bot mediante `@BotFather`.
- Obtener el token de acceso.
- Agregar el bot al grupo o canal.
- Obtener el identificador del grupo o canal.
- Verificar que el bot tenga permisos para enviar mensajes.

### Variables de correo electrónico

env
SMTP_SERVER=smtp.gmail.com
SMTP_PORT=587
EMAIL_USER=tu_correo@gmail.com
EMAIL_PASSWORD=tu_contrasena_de_aplicacion


**Requisitos:**
- Contar con una cuenta de correo electrónico.
- Generar una contraseña de aplicación si se utiliza Gmail.
- Habilitar la autenticación SMTP según el proveedor.

### Dependencias

Las dependencias están declaradas en `backend/requirements.txt`. Desde la raíz del proyecto, instálalas con:

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```


El proyecto también debe contar con la configuración de `python-dotenv` si utiliza dicha dependencia en otras partes de la aplicación.

---

## 4. Importación de los servicios

Se recomienda utilizar la instancia global de `NotificationService`:

python
from app.services import notification_service


También es posible importar los servicios individualmente:

python
from app.services import TelegramService
from app.services import EmailService
from app.services import NotificationService


## 5. Uso de TelegramService

Permite enviar mensajes a grupos, canales y chats privados.

### Enviar un mensaje

python
from app.services import TelegramService

telegram = TelegramService()

telegram.send_message(
    message="Trading Bot iniciado correctamente."
)


Si no se especifica `chat_id`, se utiliza el valor configurado en `TELEGRAM_CHAT_ID`.

### Enviar a otro grupo

python
telegram.send_message(
    message="Notificación para el grupo secundario.",
    chat_id="-1001234567890"
)


### Enviar una alerta

python
telegram.send_alert(
    title="Error en el sistema",
    message="Se detectó una interrupción en el servicio."
)


### Notificar una operación de trading

python
telegram.send_trade_notification(
    symbol="BTC/USD",
    operation="BUY",
    price=87500
)


### Parámetros disponibles en send_message

| Parámetro | Descripción | Obligatorio |
|---|---|---|
| `message` | Contenido del mensaje. | Sí |
| `chat_id` | Identificador del grupo o chat. | No |
| `parse_mode` | Formato HTML o MarkdownV2. | No |
| `disable_notification` | Enviar sin sonido. | No |

---

## 6. Uso de EmailService

Permite enviar correos electrónicos con diferentes configuraciones de destinatarios y contenido.

### Enviar un correo sencillo

python
from app.services import EmailService

email = EmailService()

email.send_email(
    subject="Trading Bot",
    recipients="usuario@gmail.com",
    body="El bot inició correctamente."
)


### Enviar a varios destinatarios

python
email.send_email(
    subject="Reporte diario de trading",
    recipients=[
        "usuario1@gmail.com",
        "usuario2@gmail.com"
    ],
    body="Se adjunta el resumen de operaciones del día."
)


### Enviar con copia y copia oculta

python
email.send_email(
    subject="Reporte de operaciones",
    recipients=["usuario@gmail.com"],
    cc=["supervisor@gmail.com"],
    bcc=["auditoria@gmail.com"],
    body="Reporte generado automáticamente."
)


### Enviar un correo con HTML

python
email.send_email(
    subject="Alerta de trading",
    recipients="usuario@gmail.com",
    body="Se detectó una nueva oportunidad.",
    html_body="""
    <html>
        <body>
            <h2> Nueva oportunidad de trading</h2>
            <p>Se ha detectado una oportunidad.</p>
            <strong>Trading Bot</strong>
        </body>
    </html>
    """
)


### Parámetros disponibles en send_email

| Parámetro | Descripción | Obligatorio |
|---|---|---|
| `subject` | Asunto del correo. | Sí |
| `recipients` | Destinatario o lista de destinatarios. | Sí |
| `body` | Contenido en texto plano. | Sí |
| `cc` | Destinatarios con copia. | No |
| `bcc` | Destinatarios con copia oculta. | No |
| `html_body` | Contenido alternativo HTML. | No |
| `reply_to` | Dirección para responder. | No |

---

## 7. Uso de NotificationService

Es el servicio centralizado que permite utilizar Telegram y correo electrónico desde una única interfaz.

### Enviar por Telegram

python
from app.services import notification_service

notification_service.send_notification(
    message="El Trading Bot está funcionando.",
    channel="telegram"
)


### Enviar por correo

python
notification_service.send_notification(
    message="El reporte diario está disponible.",
    channel="email",
    subject="Reporte diario",
    recipients=["usuario@gmail.com"]
)


### Enviar por ambos canales

python
results = notification_service.send_notification(
    message="Se detectó una nueva operación.",
    channel="all",
    subject="Nueva operación de trading",
    recipients=["usuario@gmail.com"]
)

print(results)


Resultado esperado:

python
{
    "telegram": True,
    "email": True
}


Los valores indican si cada envío se realizó correctamente.

### Enviar una alerta

python
notification_service.send_alert(
    title="Error en el sistema",
    message="No fue posible obtener información del broker.",
    channel="all",
    recipients=["administrador@gmail.com"]
)


### Notificar una operación

python
notification_service.send_trade_notification(
    symbol="BTC/USD",
    operation="BUY",
    price=87500,
    channel="all",
    recipients=["trading@gmail.com"]
)


## 8. Retorno de los métodos

Los métodos de envío individuales devuelven:

| Retorno | Significado |
|---|---|
| `True` | El servicio confirmó el envío. |
| `False` | Ocurrió un error o faltan credenciales. |

En `NotificationService`, los métodos que utilizan varios canales devuelven un diccionario con el resultado individual de cada canal.

Ejemplo:

python
{
    "telegram": True,
    "email": False
}


Esto permite identificar qué canal presentó problemas sin afectar el resultado del otro.

## 9. Buenas prácticas

1. No almacenar tokens ni contraseñas directamente en el código.
2. Mantener las credenciales en el archivo `.env`.
3. Incluir `.env` en `.gitignore`.
4. Reutilizar `notification_service` en los diferentes módulos.
5. Evitar implementar conexiones SMTP o peticiones a Telegram fuera de sus respectivos servicios.
6. Utilizar `logging` para registrar errores y eventos.
7. No enviar información sensible del usuario o credenciales en las notificaciones.

## 10. Ejemplo práctico de integración

Desde cualquier módulo del proyecto, por ejemplo `strategies`, `risk` o `brokers`, se puede utilizar el servicio directamente:

python
from app.services import notification_service


def execute_trade(symbol, operation, price):

    # Lógica de ejecución de la operación...

    notification_service.send_trade_notification(
        symbol=symbol,
        operation=operation,
        price=price,
        channel="all",
        recipients=["trading@gmail.com"]
    )


De esta manera, los módulos del proyecto únicamente solicitan las notificaciones y delegan toda la comunicación externa a la capa `services`.

---

**Nota:** Los servicios implementan envíos síncronos. Si posteriormente se requiere procesar grandes volúmenes de notificaciones, se puede incorporar una cola de tareas o procesamiento asíncrono sin modificar la lógica de negocio que genera las notificaciones.
