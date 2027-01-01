"""Zugangsdaten gehen nur an Server mit gueltigem Zertifikat (FTPS, SMTP)."""
import os
import ssl
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import metrics  # noqa: E402
import publish  # noqa: E402
import report  # noqa: E402


class Stop(Exception):
    pass


class Zertifikat(unittest.TestCase):
    def geprueft(self, ctx):
        self.assertIsNotNone(ctx)
        self.assertEqual((ctx.verify_mode, ctx.check_hostname), (ssl.CERT_REQUIRED, True))

    def test_ftps_upload(self):
        with mock.patch("ftplib.FTP_TLS", side_effect=Stop) as ftp, self.assertRaises(Stop):
            publish.upload([])
        self.geprueft(ftp.call_args.kwargs.get("context"))

    def test_ftps_log_abruf(self):
        with mock.patch("ftplib.FTP_TLS", side_effect=Stop) as ftp, mock.patch.multiple(metrics, LOG_FTP_USER="u", LOG_FTP_PASS="p"), \
                self.assertRaises(Stop):
            metrics.fetch_logs(None)
        self.geprueft(ftp.call_args.kwargs.get("context"))

    def test_berichtsmail(self):
        env = dict(SMTP_HOST="h", MAIL_FROM="a@example.org", MAIL_TO="b@example.org")
        with tempfile.NamedTemporaryFile() as f, mock.patch.dict(os.environ, env), mock.patch("smtplib.SMTP") as smtp:
            report.send_mail(f.name, f.name, "x")
        self.geprueft(smtp.return_value.__enter__.return_value.starttls.call_args.kwargs.get("context"))


if __name__ == "__main__":
    unittest.main()
