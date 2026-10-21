import os
import unittest
from unittest.mock import patch

import email_notifications


class EmailNotificationTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(email_notifications.smtplib, "SMTP") as smtp:
            self.assertFalse(email_notifications.send_email_notification("subject", "body", has_issues=True))
            smtp.assert_not_called()

    def test_issue_only_mode_skips_clean_runs(self):
        env = {
            "EMAIL_NOTIFICATIONS": "true",
            "EMAIL_ONLY_ON_ISSUES": "true",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_FROM": "checker@example.test",
            "SMTP_TO": "owner@example.test",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(email_notifications.smtplib, "SMTP") as smtp:
            self.assertFalse(email_notifications.send_email_notification("subject", "body", has_issues=False))
            smtp.assert_not_called()

    def test_sends_using_starttls(self):
        env = {
            "EMAIL_NOTIFICATIONS": "true",
            "EMAIL_ONLY_ON_ISSUES": "false",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": "587",
            "SMTP_USE_TLS": "true",
            "SMTP_USERNAME": "checker@example.test",
            "SMTP_PASSWORD": "secret-test-value",
            "SMTP_FROM": "checker@example.test",
            "SMTP_TO": "one@example.test, two@example.test",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(email_notifications.smtplib, "SMTP") as smtp:
            server = smtp.return_value.__enter__.return_value
            self.assertTrue(email_notifications.send_email_notification("subject", "body"))
            server.starttls.assert_called_once()
            server.login.assert_called_once_with("checker@example.test", "secret-test-value")
            server.send_message.assert_called_once()
            self.assertEqual(server.send_message.call_args.args[0]["To"], "one@example.test, two@example.test")

    def test_force_bypasses_issue_only_filter_for_test_email(self):
        env = {
            "EMAIL_NOTIFICATIONS": "true",
            "EMAIL_ONLY_ON_ISSUES": "true",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_FROM": "checker@example.test",
            "SMTP_TO": "owner@example.test",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(email_notifications.smtplib, "SMTP") as smtp:
            server = smtp.return_value.__enter__.return_value
            self.assertTrue(email_notifications.send_email_notification("test", "body", force=True))
            server.send_message.assert_called_once()

    def test_smtp_failure_does_not_raise(self):
        env = {
            "EMAIL_NOTIFICATIONS": "true",
            "EMAIL_ONLY_ON_ISSUES": "false",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_FROM": "checker@example.test",
            "SMTP_TO": "owner@example.test",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(email_notifications.smtplib, "SMTP", side_effect=OSError("connection failed")):
            self.assertFalse(email_notifications.send_email_notification("subject", "body"))


    def test_backup_summary_treats_crc_conflicts_as_issues(self):
        subject, body, has_issues = email_notifications.build_backup_email_summary(
            17, "COMPLETED", 4, 1, 0, 2, "Backup finalizado con conflictos pendientes", "es"
        )
        self.assertTrue(has_issues)
        self.assertIn("copia #17", subject)
        self.assertIn("Conflictos CRC32 pendientes: 2", body)
        self.assertIn("4", body)

    def test_clean_backup_summary_is_not_an_issue(self):
        subject, body, has_issues = email_notifications.build_backup_email_summary(
            18, "COMPLETED", 4, 2, 0, 0, "Backup finalizado", "en"
        )
        self.assertFalse(has_issues)
        self.assertIn("backup result #18", subject)
        self.assertIn("Pending CRC32 conflicts: 0", body)

    def test_cancelled_backup_summary_needs_attention(self):
        _subject, _body, has_issues = email_notifications.build_backup_email_summary(
            19, "CANCELLED", 1, 0, 0, 0, "Cancelled", "en"
        )
        self.assertTrue(has_issues)


if __name__ == "__main__":
    unittest.main()
