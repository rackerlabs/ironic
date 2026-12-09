#
# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

"""Tests for explicit outbound trust installation."""

import hashlib
import ssl
from unittest import mock

from oslotest import base
import sushy

from ironic.common import exception
from ironic.drivers.modules.drac import client_trust


_NODE = '12345678-1234-4234-8234-123456789abc'


_CERT_0 = """-----BEGIN CERTIFICATE-----
MIIBKTCB0KADAgECAhQnaJLcGiD+Kvdotc0rZVO9K0ZT1jAKBggqhkjOPQQDAjAV
MRMwEQYDVQQDDApleGlzdGluZy1hMB4XDTI2MDEwMTAwMDAwMFoXDTM2MDEwMTAw
MDAwMFowFTETMBEGA1UEAwwKZXhpc3RpbmctYTBZMBMGByqGSM49AgEGCCqGSM49
AwEHA0IABB9xWKVE3aI3JcLaIf8qN99YvvC8JM8T+W+clXve14HtKnCAj2h6cz/T
Mfw7CfWqPRzyWhi1FChPZNc44rjbOzAwCgYIKoZIzj0EAwIDSAAwRQIhAKbYuikM
CYSSl1QpYddt2tTHRAS0GniNGRLxZ9GwPGB0AiBY4Km1qhO/VT04uCEkutwe4poC
9EQqcd7RHqThm5hdKg==
-----END CERTIFICATE-----
"""

_CERT_1 = """-----BEGIN CERTIFICATE-----
MIIBKTCB0KADAgECAhRrJMNikPoMWla0WY/9X3Lr5OKBpTAKBggqhkjOPQQDAjAV
MRMwEQYDVQQDDApleGlzdGluZy1iMB4XDTI2MDEwMTAwMDAwMFoXDTM2MDEwMTAw
MDAwMFowFTETMBEGA1UEAwwKZXhpc3RpbmctYjBZMBMGByqGSM49AgEGCCqGSM49
AwEHA0IABO+s5tl9oBiRj3T70973khZ+LztaII4RQHkUo/PsCD4RaZ1V+evTt6/d
xvB1wQ60Am20d8I/3f+hrOx+7ZMSX9wwCgYIKoZIzj0EAwIDSAAwRQIgE4MVDECP
Lkq4OexqD7O9OJLIq1SH/gMKb42QflxrBzECIQC95pH3DbwL93hgOaJAE6Gk/0Ag
hkXVvRBAoEiOdqwMeA==
-----END CERTIFICATE-----
"""

_CERT_2 = """-----BEGIN CERTIFICATE-----
MIIBKzCB0qADAgECAhQDjGIF5bGu9729Rp9KaTCMKxxG4DAKBggqhkjOPQQDAjAW
MRQwEgYDVQQDDAtkZXN0aW5hdGlvbjAeFw0yNjAxMDEwMDAwMDBaFw0zNjAxMDEw
MDAwMDBaMBYxFDASBgNVBAMMC2Rlc3RpbmF0aW9uMFkwEwYHKoZIzj0CAQYIKoZI
zj0DAQcDQgAE2+sqz7DFqJnjy6vzXzuYx99Br6ONsA5GTqXK2jPhxKsSF3rkV4gH
ktLvJpRhoUe2dIcOLYGGkXS+bbal/ABYezAKBggqhkjOPQQDAgNIADBFAiAtiQkL
aQ1yz8tryVC2vljEpNsrPY4QhEx3FHafzCh06AIhANpaaXaIpUztzFSgiGWknzz9
3AY7vVHecY9kEzQktN7t
-----END CERTIFICATE-----
"""

# Self-signed root with BasicConstraints CA:TRUE; no private key is retained.
_CA_CERT = """-----BEGIN CERTIFICATE-----
MIIBPTCB5KADAgECAgEBMAoGCCqGSM49BAMCMB4xHDAaBgNVBAMME2Rlc3RpbmF0
aW9uLXJvb3QtY2EwHhcNMjYwMTAxMDAwMDAwWhcNMzYwMTAxMDAwMDAwWjAeMRww
GgYDVQQDDBNkZXN0aW5hdGlvbi1yb290LWNhMFkwEwYHKoZIzj0CAQYIKoZIzj0D
AQcDQgAE5y5LrBwyVJP/kScT3ar4no+7ncV0zpooVw6F3j6KASDCwPs2OsOuDiNk
l0vIi2LUc6ULqUxpkxAmdVnrowS1r6MTMBEwDwYDVR0TAQH/BAUwAwEB/zAKBggq
hkjOPQQDAgNIADBFAiB+AexdXRMTvqSeEq+FcAmIAAScFlQtmTQGYDetjbfNvwIh
AMLB1oSCuH2OGJ5+YWTBqvZ9c4CPm77kO9Oozpw7R3V+
-----END CERTIFICATE-----
"""



def _sha256(pem):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()

class ClientTrustTestCase(base.BaseTestCase):

    def setUp(self):
        super().setUp()
        self.card = mock.Mock()

    def test_read_fingerprints(self):
        self.card.export_client_trust_certificate.return_value = (
            _CERT_1 + _CERT_0 + _CERT_1)
        self.assertEqual(sorted([_sha256(_CERT_0), _sha256(_CERT_1)]),
                         client_trust.get_fingerprints(self.card))
        self.card.import_client_trust_certificate.assert_not_called()

    def test_read_empty_trust(self):
        self.card.export_client_trust_certificate.return_value = None
        self.assertEqual([], client_trust.get_fingerprints(self.card))
        self.card.import_client_trust_certificate.assert_not_called()

    def test_read_malformed_trust_fails(self):
        for bundle in ('', 'not PEM',
                       '-----BEGIN CERTIFICATE-----\n'
                       'bm90IGEgY2VydGlmaWNhdGU=\n'
                       '-----END CERTIFICATE-----\n'):
            with self.subTest(bundle=bundle):
                self.card.export_client_trust_certificate.return_value = bundle
                error = self.assertRaises(exception.RedfishError,
                                          client_trust.get_fingerprints,
                                          self.card)
                self.assertIn('Cannot read malformed existing outbound trust:',
                              str(error))
                self.assertIsInstance(
                    error.__cause__, (ValueError, ssl.SSLError))
                self.assertIn(str(error.__cause__), str(error))
                self.card.import_client_trust_certificate.assert_not_called()

    def test_read_export_failure_is_not_empty_trust(self):
        error = sushy.exceptions.SushyError('Export failed')
        self.card.export_client_trust_certificate.side_effect = error
        raised = self.assertRaises(sushy.exceptions.SushyError,
                                   client_trust.get_fingerprints, self.card)
        self.assertIs(error, raised)
        self.card.import_client_trust_certificate.assert_not_called()

    def test_preserves_all_existing_and_deduplicates(self):
        existing = _CERT_0 + _CERT_1
        expected = existing + _CERT_2
        self.card.export_client_trust_certificate.side_effect = [
            existing, _CERT_2 + _CERT_1 + _CERT_0]
        client_trust.add_certificate(self.card, _CERT_1 + _CERT_2, _NODE)
        self.card.import_client_trust_certificate.assert_called_once_with(
            expected)
        self.assertEqual([mock.call.export_client_trust_certificate(),
                          mock.call.import_client_trust_certificate(expected),
                          mock.call.export_client_trust_certificate()],
                         self.card.mock_calls)

    def test_empty_slot(self):
        self.card.export_client_trust_certificate.side_effect = [None, _CERT_2]
        client_trust.add_certificate(self.card, _CERT_2, _NODE)
        self.card.import_client_trust_certificate.assert_called_once_with(
            _CERT_2)

    def test_already_installed(self):
        self.card.export_client_trust_certificate.return_value = (
            _CERT_0 + _CERT_2)
        client_trust.add_certificate(self.card, _CERT_2, _NODE)
        self.card.import_client_trust_certificate.assert_not_called()

    def test_ca_only_empty_slot(self):
        self.card.export_client_trust_certificate.side_effect = [
            None, _CA_CERT]
        client_trust.add_certificate(self.card, _CA_CERT, _NODE)
        self.assertEqual([mock.call.export_client_trust_certificate(),
                          mock.call.import_client_trust_certificate(_CA_CERT),
                          mock.call.export_client_trust_certificate()],
                         self.card.mock_calls)

    def test_ca_preserves_existing_certificates(self):
        existing = _CERT_0 + _CERT_1
        expected = existing + _CA_CERT
        self.card.export_client_trust_certificate.side_effect = [
            existing, _CA_CERT + _CERT_1 + _CERT_0]
        client_trust.add_certificate(self.card, _CA_CERT, _NODE)
        self.assertEqual([mock.call.export_client_trust_certificate(),
                          mock.call.import_client_trust_certificate(expected),
                          mock.call.export_client_trust_certificate()],
                         self.card.mock_calls)

    def test_existing_ca_is_not_reimported(self):
        self.card.export_client_trust_certificate.return_value = (
            _CERT_0 + _CA_CERT)
        client_trust.add_certificate(self.card, _CA_CERT, _NODE)
        self.assertEqual([mock.call.export_client_trust_certificate()],
                         self.card.mock_calls)

    def test_invalid_input_has_no_device_calls(self):
        invalid_pem = ('-----BEGIN CERTIFICATE-----bad'
                       '-----END CERTIFICATE-----')
        for value in (None, '', 'not PEM', _CERT_2 + 'private-key',
                      invalid_pem):
            self.assertRaises(exception.InvalidParameterValue,
                              client_trust.add_certificate, self.card, value,
                              _NODE)
        self.card.assert_not_called()
        self.assertEqual([], self.card.mock_calls)

    def test_malformed_existing_is_not_replaced(self):
        self.card.export_client_trust_certificate.return_value = 'bad'
        self.assertRaises(exception.RedfishError, client_trust.add_certificate,
                          self.card, _CERT_2, _NODE)
        self.card.import_client_trust_certificate.assert_not_called()

    def test_truncated_bundle_restores_original(self):
        original = _CERT_0 + _CERT_1
        self.card.export_client_trust_certificate.side_effect = [
            original, _CERT_2, original]
        self.assertRaises(exception.RedfishError, client_trust.add_certificate,
                          self.card, _CERT_2, _NODE)
        self.assertEqual([mock.call(original + _CERT_2), mock.call(original)],
                         self.card.import_client_trust_certificate.call_args_list)

    def test_import_failure_restores_original(self):
        self.card.export_client_trust_certificate.side_effect = [
            _CERT_0, _CERT_0]
        update_error = RuntimeError('rejected')
        self.card.import_client_trust_certificate.side_effect = [
            update_error, None]
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_2, _NODE)
        self.assertIn('original bundle was restored and verified', str(error))
        self.assertIn('rejected', str(error))
        self.assertIs(update_error, error.__cause__)
        self.assertEqual(mock.call(_CERT_0),
                         self.card.import_client_trust_certificate.call_args)

    def test_import_failure_with_empty_original_slot(self):
        self.card.export_client_trust_certificate.return_value = None
        update_error = RuntimeError('rejected')
        self.card.import_client_trust_certificate.side_effect = update_error
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_2, _NODE)
        self.assertIn('original slot was empty', str(error))
        self.assertIn('no bundle was restored', str(error))
        self.assertIn('rejected', str(error))
        self.assertIs(update_error, error.__cause__)
        self.card.import_client_trust_certificate.assert_called_once_with(
            _CERT_2)

    def test_import_failure_with_empty_original_slot_reports_slot(self):
        self.card.export_client_trust_certificate.return_value = None
        self.card.import_client_trust_certificate.side_effect = (
            RuntimeError('rejected'))
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_2, _NODE)
        self.assertIn('the slot is empty', str(error))
        self.assertIn(_sha256(_CERT_2), str(error))

    def test_partial_import_into_empty_slot_reports_kept_certificates(self):
        self.card.export_client_trust_certificate.side_effect = [
            None, _CERT_2, _CERT_2]
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_1 + _CERT_2, _NODE)
        message = str(error)
        self.assertIn('readback differs', message)
        self.assertIn('the slot now holds SHA-256 fingerprints: %s'
                      % _sha256(_CERT_2), message)
        self.assertIn('Requested SHA-256 fingerprints: %s' % ', '.join(
            sorted([_sha256(_CERT_1), _sha256(_CERT_2)])), message)
        self.card.import_client_trust_certificate.assert_called_once_with(
            _CERT_1 + _CERT_2)

    @mock.patch.object(client_trust, 'LOG', autospec=True)
    def test_empty_slot_failure_when_readback_also_fails(self, log):
        update_error = RuntimeError('rejected')
        self.card.export_client_trust_certificate.side_effect = [
            None, RuntimeError('export broke')]
        self.card.import_client_trust_certificate.side_effect = update_error
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_2, _NODE)
        self.assertIn('rejected', str(error))
        self.assertIn('could not be read back (export broke)', str(error))
        self.assertIs(update_error, error.__cause__)
        self.assertTrue(any('Reading back outbound trust' in c.args[0]
                            for c in log.warning.call_args_list))

    def test_restore_failure_requires_recovery(self):
        self.card.export_client_trust_certificate.side_effect = [
            _CERT_0, _CERT_2, _CERT_2]
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_2, _NODE)
        self.assertIn('operator recovery is required', str(error))
        self.assertIn('from the conductor log', str(error))
        self.assertIsInstance(error.__cause__, ValueError)

    @mock.patch.object(client_trust, 'LOG', autospec=True)
    def test_original_logged_before_import(self, log):
        self.card.export_client_trust_certificate.side_effect = [
            _CERT_0, _CERT_0 + _CERT_2]
        fingerprint = hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(_CERT_0)).hexdigest()

        def check_saved_bundle(bundle):
            context = log.info.call_args.args[1]
            self.assertEqual(_NODE, context['node'])
            self.assertEqual(_CERT_0, context['original'])
            self.assertEqual(fingerprint, context['fingerprints'])

        self.card.import_client_trust_certificate.side_effect = (
            check_saved_bundle)
        client_trust.add_certificate(self.card, _CERT_2, _NODE)
        self.assertEqual(2, log.info.call_count)
        self.assertEqual(_NODE, log.info.call_args.args[1]['node'])
        self.assertIn(fingerprint,
                      log.info.call_args.args[1]['fingerprints'])

    def test_both_errors_visible_when_restore_import_fails(self):
        self.card.export_client_trust_certificate.return_value = _CERT_0
        update_error = RuntimeError('update rejected')
        restore_error = RuntimeError('restore rejected')
        self.card.import_client_trust_certificate.side_effect = [
            update_error, restore_error]
        error = self.assertRaises(exception.RedfishError,
                                  client_trust.add_certificate,
                                  self.card, _CERT_2, _NODE)
        self.assertIn('update rejected', str(error))
        self.assertIn('restore rejected', str(error))
        self.assertIn(hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(_CERT_0)).hexdigest(), str(error))
        self.assertIs(restore_error, error.__cause__)
