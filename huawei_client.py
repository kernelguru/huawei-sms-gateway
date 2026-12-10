# -*- coding: utf-8 -*-
import re

from huawei_lte_api.Client import Client
from huawei_lte_api.Connection import Connection


class HuaweiGateway:
    @staticmethod
    def send_sms(url, username, password, phone_number, message: str):
        """Sendet eine SMS ueber das Modem.

        Rueckgabe: (success, msg, retryable). retryable ist nur True, wenn der
        Fehler auftrat, bevor der Sendebefehl an das Modem ging (Verbindung/Login).
        Dann ist ein erneuter Versuch sicher und erzeugt keine doppelte SMS.
        """
        clean_phone = re.sub(r'[^\d+]', '', str(phone_number or ''))
        if not clean_phone:
            return False, "Ungueltige Empfaenger-Rufnummer", False

        send_attempted = False
        try:
            with Connection(url, username=username, password=password) as connection:
                client = Client(connection)
                send_attempted = True
                client.sms.send_sms(phone_numbers=[clean_phone], message=message)
            return True, f"SMS erfolgreich an {clean_phone} gesendet", False
        except Exception as e:
            return False, f"Huawei Modem Fehler: {str(e)}", not send_attempted
