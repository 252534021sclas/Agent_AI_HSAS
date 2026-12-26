import os
import ssl
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

SMTP_SERVER = 'smtp.gmail.com'
SMTP_PORT = 587
SENDER_EMAIL = os.getenv('HSAS_SMTP_USER')
SENDER_PASSWORD = os.getenv('HSAS_SMTP_PASSWORD')
SMTP_SERVER = os.getenv('HSAS_SMTP_HOST', SMTP_SERVER)
SMTP_PORT = int(os.getenv('HSAS_SMTP_PORT', SMTP_PORT))


def send_email(to_email, subject, body):
    if os.getenv('HSAS_DISABLE_EMAIL')=='1' or not (SENDER_EMAIL and SENDER_PASSWORD and to_email):
        return {'success':False,'message':'Email unavailable or missing recipient'}
    try:
        msg = MIMEMultipart()
        msg['From'] = SENDER_EMAIL
        msg['To'] = to_email
        msg['Subject'] = subject
        msg.attach(MIMEText(body, 'plain'))
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=10) as server:
            server.starttls(context=ssl.create_default_context())
            server.login(SENDER_EMAIL, SENDER_PASSWORD)
            server.sendmail(SENDER_EMAIL, [to_email], msg.as_string())
        return {'success':True, 'message':'Email sent successfully'}
    except (OSError, smtplib.SMTPException, ValueError):
        return {'success':False, 'message':'Email delivery failed'}


def send_notification_email(email_data):
    if not email_data.get('requires_email', False):
        return {'success': True, 'message': 'No email required'}
    
    return send_email(
        email_data.get('email_to'),
        email_data.get('email_subject', 'Hospital Notification'),
        email_data.get('email_body', 'Notification from MediCore AI')
    )