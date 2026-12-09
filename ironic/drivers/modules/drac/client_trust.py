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

"""Explicit, additive management of Dell outbound HTTPS trust."""

import hashlib
import re
import ssl

from oslo_log import log as logging

from ironic.common import exception
from ironic.common.i18n import _


LOG = logging.getLogger(__name__)

_PEM = re.compile(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----',
                  re.DOTALL)


def _certificates(pem):
    """Validate a certificate-only bundle and index it by DER contents."""
    if not isinstance(pem, str) or not pem.strip():
        raise ValueError('Expected a non-empty PEM certificate bundle')
    blocks = _PEM.findall(pem)
    if not blocks or _PEM.sub('', pem).strip():
        raise ValueError('Expected only PEM certificates')
    certificates = {}
    for block in blocks:
        # Validate actual X.509, not just base64; no network or trust bypass.
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(
            cadata=block)
        certificates[ssl.PEM_cert_to_DER_cert(block)] = block + '\n'
    return certificates


def _fingerprints(certificates):
    """Return SHA-256 fingerprints of DER-indexed certificates."""
    return ', '.join(sorted(hashlib.sha256(der).hexdigest()
                            for der in certificates))


def get_fingerprints(card):
    """Read outbound trust without importing or changing certificates."""
    bundle = card.export_client_trust_certificate()
    if bundle is None:
        return []
    try:
        certificates = _certificates(bundle)
    except (ValueError, ssl.SSLError) as exc:
        raise exception.RedfishError(
            error=_('Cannot read malformed existing outbound trust: '
                    '%(error)s') % {'error': exc}) from exc
    return sorted(hashlib.sha256(der).hexdigest() for der in certificates)


def _readback_matches(card, expected):
    """Check that outbound trust contains exactly the expected certificates."""
    applied = _certificates(card.export_client_trust_certificate())
    return applied.keys() == expected.keys()


def _describe_slot(card, node_uuid):
    """Describe what outbound trust currently holds, for error reporting."""
    try:
        current = card.export_client_trust_certificate()
        if current is None:
            return _('the slot is empty')
        return _('the slot now holds SHA-256 fingerprints: %s') % (
            _fingerprints(_certificates(current)))
    except Exception as describe_error:
        LOG.warning('Reading back outbound trust for node %(node)s after a '
                    'failed update also failed: %(error)s',
                    {'node': node_uuid, 'error': describe_error})
        return _('the slot contents could not be read back '
                 '(%s)') % describe_error


def _restore(card, node_uuid, original, existing, update_error):
    """Restore and verify the original populated outbound trust bundle."""
    try:
        card.import_client_trust_certificate(original)
        if not _readback_matches(card, existing):
            raise ValueError('Outbound trust restore differs')
    except Exception as restore_error:
        LOG.exception('Restoring original outbound trust for node %(node)s '
                      'failed: %(error)s. The original bundle was logged '
                      'before the update.',
                      {'node': node_uuid, 'error': restore_error})
        raise exception.RedfishError(
            error=_('Outbound trust update failed (%(update_error)s) and '
                    'restoration failed (%(restore_error)s); operator '
                    'recovery is required: restore the original outbound '
                    'trust bundle (SHA-256 fingerprints: %(fingerprints)s) '
                    'from the conductor log and verify its contents before '
                    'retrying') % {
                'update_error': update_error,
                'restore_error': restore_error,
                'fingerprints': _fingerprints(existing)}) from restore_error


def add_certificate(card, certificate, node_uuid):
    """Add supplied public trust without removing any existing certificate.

    The caller holds the Ironic node lock. No other certificate types or
    consumer settings are accessed. Repeated installation performs no import.
    """
    try:
        additions = _certificates(certificate)
    except (ValueError, ssl.SSLError):
        raise exception.InvalidParameterValue(
            _('certificate must contain only valid PEM X.509 certificates'))

    original = card.export_client_trust_certificate()
    try:
        existing = _certificates(original) if original is not None else {}
    except (ValueError, ssl.SSLError):
        raise exception.RedfishError(
            error=_('Cannot preserve malformed existing outbound trust; '
                    'no certificate was imported'))
    if additions.keys() <= existing.keys():
        return
    LOG.info('Updating outbound trust for node %(node)s. Original bundle '
             '(SHA-256 fingerprints: %(fingerprints)s):\n%(original)s',
             {'node': node_uuid,
              'fingerprints': _fingerprints(existing) or 'none',
              'original': original or '(empty)'})
    expected = dict(existing)
    expected.update({key: value for key, value in additions.items()
                     if key not in existing})
    try:
        card.import_client_trust_certificate(''.join(expected.values()))
        if not _readback_matches(card, expected):
            raise ValueError('Outbound trust readback differs')
    except Exception as update_error:
        LOG.warning('Outbound trust update for node %(node)s failed: '
                    '%(error)s', {'node': node_uuid, 'error': update_error},
                    exc_info=True)
        # Import is whole-slot replacement on iDRAC. Restore and verify the
        # original bundle if the firmware rejects or truncates the new one.
        if original is not None:
            _restore(card, node_uuid, original, existing, update_error)
            LOG.info('Restored original outbound trust for node %(node)s',
                     {'node': node_uuid})
            raise exception.RedfishError(
                error=_('Outbound trust update failed: %(error)s; the '
                        'original bundle was restored and verified') % {
                    'error': update_error}) from update_error
        # The slot cannot be cleared through Redfish, so report what the
        # firmware kept rather than leaving the operator to inspect it.
        raise exception.RedfishError(
            error=_('Outbound trust update failed: %(error)s; the original '
                    'slot was empty, so no bundle was restored and '
                    '%(current)s. Requested SHA-256 fingerprints: '
                    '%(expected)s. Inspect outbound trust before '
                    'retrying') % {
                'error': update_error,
                'current': _describe_slot(card, node_uuid),
                'expected': _fingerprints(expected)}) from update_error
    LOG.info('Added outbound trust for node %(node)s (SHA-256 fingerprints: '
             '%(fingerprints)s)',
             {'node': node_uuid, 'fingerprints': _fingerprints(expected)})
