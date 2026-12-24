"""External notification delivery helpers."""
import requests

def send_webhook_notification(scan_id, corrupt_count, missing_count, get_config_func):
    """Send scan findings through the configured webhook, if any."""
    webhook_url = get_config_func('webhook_url')
    if not webhook_url:
        return

    payload = {
        "text": f"⚠️ **Verificador de Fotos Synology - Ejecución #{scan_id}**\n"
                f"- Fotos corruptas: {corrupt_count}\n"
                f"- Fotos desaparecidas: {missing_count}\n"
                f"Accede a la interfaz web para revisar los detalles o moverlas a cuarentena."
    }
    try:
        requests.post(webhook_url, json=payload, timeout=10)
    except Exception as e:
        print(f"Error enviando notificación por webhook: {e}")
