# -*- coding: utf-8 -*-
#
# Copyright 2014 Red Hat, Inc.
# All Rights Reserved.
# Copyright (c) 2017-2021 Dell Inc. or its subsidiaries.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""
Test class for DRAC management interface
"""

import hashlib
import json
import os
import ssl
import tempfile
from unittest import mock

import sushy

import ironic.common.boot_devices
from ironic.common import exception
from ironic.common import snmpv3
from ironic.common import states
from ironic.common import tenant_user
from ironic.conductor import task_manager
from ironic.conductor import utils as manager_utils
from ironic.drivers.modules.drac import management as drac_mgmt
from ironic.drivers.modules.drac import utils as drac_utils
from ironic.drivers.modules.redfish import utils as redfish_utils
from ironic import objects
from ironic.tests.unit.drivers.modules.drac import utils as test_utils
from ironic.tests.unit.objects import utils as obj_utils


INFO_DICT = test_utils.INFO_DICT


_OIDC_CERTIFICATE = ssl.DER_cert_to_PEM_cert(b'certificate-data')
_OIDC_FINGERPRINT = hashlib.sha256(b'certificate-data').hexdigest()


class DracRedfishManagementTestCase(test_utils.BaseDracTest):

    def setUp(self):
        super(DracRedfishManagementTestCase, self).setUp()
        self.node = obj_utils.create_test_node(self.context,
                                               driver='idrac',
                                               driver_info=INFO_DICT)
        self.management = drac_mgmt.DracRedfishManagement()

        self.config(enabled_hardware_types=['idrac'],
                    enabled_power_interfaces=['idrac-redfish'],
                    enabled_management_interfaces=['idrac-redfish'])

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.certificate_dir = tmp.name

    def _write_certificate(self, contents):
        path = os.path.join(self.certificate_dir, 'oidc-ca.pem')
        with open(path, 'w') as cert_file:
            cert_file.write(contents)
        return path

    @mock.patch.object(drac_mgmt.client_trust, 'add_certificate',
                       autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    def test_add_client_trust_certificate(self, execute, add):
        task = mock.Mock()
        self.management.add_client_trust_certificate(task, 'supplied-pem')
        execute.assert_called_once_with(
            task, 'add outbound HTTPS trust certificate', mock.ANY)
        manager = mock.Mock()
        execute.call_args.args[2](manager)
        add.assert_called_once_with(manager.idrac_card_service, 'supplied-pem',
                                    task.node.uuid)
        self.assertEqual([], task.mock_calls)

    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_clear_job_queue(self, mock_redfish_utils):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value

        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.clear_job_queue(task)
            mock_manager_oem.job_service.delete_jobs.assert_called_once_with(
                job_ids=['JID_CLEARALL'])

    @mock.patch.object(drac_mgmt, 'LOG', autospec=True)
    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_clear_job_queue_missing_attr_verify_step(self,
                                                      mock_redfish_utils,
                                                      mock_log):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value
        mock_manager_oem.job_service.delete_jobs.side_effect = (
            exception.RedfishError("Oem/Dell/DellJobService is missing"))
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.node.provision_state = states.VERIFYING
            task.driver.management.clear_job_queue(task)
            mock_log.warning.assert_called_once_with(
                'iDRAC on node %(node)s does not support '
                'clearing Lifecycle Controller job queue '
                'using the idrac-redfish driver. '
                'If using iDRAC9, consider upgrading firmware.',
                {'node': task.node.uuid})

    @mock.patch.object(drac_mgmt, 'LOG', autospec=True)
    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_clear_job_queue_missing_attr_clean_step(self,
                                                     mock_redfish_utils,
                                                     mock_log):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value
        mock_manager_oem.job_service.delete_jobs.side_effect = (
            exception.RedfishError("Oem/Dell/DellJobService is missing"))
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.node.provision_state = states.CLEANING
            self.assertRaises(ironic.common.exception.RedfishError,
                              task.driver.management.clear_job_queue, task)

    @mock.patch.object(redfish_utils, 'wait_until_get_system_ready',
                       autospec=True)
    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_reset_idrac(self, mock_redfish_utils, mock_wait_system_ready):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value

        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.reset_idrac(task)
            mock_manager_oem.reset_idrac.assert_called_once_with()

    @mock.patch.object(redfish_utils, 'wait_until_get_system_ready',
                       autospec=True)
    @mock.patch.object(drac_mgmt, 'LOG', autospec=True)
    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_reset_idrac_missing_attr_verify_step(self,
                                                  mock_redfish_utils,
                                                  mock_log,
                                                  mock_wait_system_ready):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value
        mock_manager_oem.reset_idrac.side_effect = (
            exception.RedfishError("Oem/Dell/DelliDRACCardService is missing"))
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.node.provision_state = states.VERIFYING
            task.driver.management.reset_idrac(task)
            mock_log.warning.assert_called_once_with(
                'iDRAC on node %(node)s does not support '
                'iDRAC reset using the idrac-redfish driver. '
                'If using iDRAC9, consider upgrading firmware. ',
                {'node': task.node.uuid})

    @mock.patch.object(redfish_utils, 'wait_until_get_system_ready',
                       autospec=True)
    @mock.patch.object(drac_mgmt, 'LOG', autospec=True)
    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_reset_idrac_missing_attr_clean_step(self,
                                                 mock_redfish_utils,
                                                 mock_log,
                                                 mock_wait_system_ready):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value
        mock_manager_oem.reset_idrac.side_effect = (
            exception.RedfishError("Oem/Dell/DelliDRACCardService is missing"))
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.node.provision_state = states.CLEANING
            self.assertRaises(ironic.common.exception.RedfishError,
                              task.driver.management.reset_idrac, task)

    @mock.patch.object(redfish_utils, 'wait_until_get_system_ready',
                       autospec=True)
    @mock.patch.object(drac_utils, 'redfish_utils', autospec=True)
    def test_known_good_state(self, mock_redfish_utils,
                              mock_wait_system_ready):
        mock_system = mock_redfish_utils.get_system.return_value
        mock_manager = mock.MagicMock()
        mock_system.managers = [mock_manager]
        mock_manager_oem = mock_manager.get_oem_extension.return_value

        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.known_good_state(task)
            mock_manager_oem.job_service.delete_jobs.assert_called_once_with(
                job_ids=['JID_CLEARALL'])
            mock_manager_oem.reset_idrac.assert_called_once_with()

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_ntp_servers(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.set_ntp_servers(
                task, ntp_servers=['10.0.0.1', '10.0.0.2'],
                timezone='US/Central')
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'NTPConfigGroup.1.NTPEnable': 'Enabled',
            'NTPConfigGroup.1.NTP1': '10.0.0.1',
            'NTPConfigGroup.1.NTP2': '10.0.0.2',
            'NTPConfigGroup.1.NTP3': '',
            'Time.1.Timezone': 'US/Central',
        }, target='iDRAC')

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_ntp_servers_disable_and_extra(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.set_ntp_servers(
                task, ntp_servers=[], enable_ntp=False,
                extra_attributes={'NTPConfigGroup.1.NTPMaxDist': '16'})
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'NTPConfigGroup.1.NTPEnable': 'Disabled',
            'NTPConfigGroup.1.NTP1': '',
            'NTPConfigGroup.1.NTP2': '',
            'NTPConfigGroup.1.NTP3': '',
            'NTPConfigGroup.1.NTPMaxDist': '16',
        }, target='iDRAC')

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_ntp_servers_invalid(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                task.driver.management.set_ntp_servers,
                task, ntp_servers='10.0.0.1')
        self.assertFalse(mock_set_attrs.called)

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_ntp_servers_too_many(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                task.driver.management.set_ntp_servers,
                task, ntp_servers=['1', '2', '3', '4'])
        self.assertFalse(mock_set_attrs.called)

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_dns_servers(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.set_dns_servers(
                task, dns_servers=['10.0.0.53'],
                dns_domain_name='example.com')
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'IPv4.1.DNSFromDHCP': 'Disabled',
            'IPv4Static.1.DNSFromDHCP': 'Disabled',
            'NIC.1.DNSDomainFromDHCP': 'Disabled',
            'NIC.1.DNSDomainNameFromDHCP': 'Disabled',
            'IPv4Static.1.DNS1': '10.0.0.53',
            'IPv4Static.1.DNS2': '',
            'NIC.1.DNSDomainName': 'example.com',
        }, target='iDRAC')

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_ntp_servers_invalid_extra_attributes(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                task.driver.management.set_ntp_servers,
                task, ntp_servers=['10.0.0.1'],
                extra_attributes=['NTPConfigGroup.1.NTPMaxDist'])
        self.assertFalse(mock_set_attrs.called)

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_dns_servers_invalid(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                task.driver.management.set_dns_servers,
                task, dns_servers='10.0.0.53')
        self.assertFalse(mock_set_attrs.called)

    @mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                       return_value=1000.0)
    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    @mock.patch.object(drac_mgmt.drac_utils, 'get_dell_attributes',
                       autospec=True)
    def _test_set_oidc_config(self, mock_get_attrs, mock_set_attrs,
                              mock_time, step_type='clean'):
        mock_get_attrs.return_value = {
            'OpenIDConnectServer.1.RegistrationStatus': json.dumps({
                'Action': 'register', 'HTTP Status': '201',
                'Request Status': 'Success', 'Sequence': '3'})}
        step = {'interface': 'management', 'step': 'set_oidc_config'}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            if step_type == 'clean':
                task.node.clean_step = step
            else:
                task.node.service_step = step
            result = task.driver.management.set_oidc_config(
                task, discovery_url='https://idp/.well-known/'
                                    'openid-configuration',
                initial_access_token='initial-token',
                https_certificate=_OIDC_CERTIFICATE, name='corp-sso')
            info = task.node.driver_internal_info
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'OpenIDConnectServer.1.Enabled': '1',
            'OpenIDConnectServer.1.Name': 'corp-sso',
            'OpenIDConnectServer.1.DiscoveryURL':
                'https://idp/.well-known/openid-configuration',
            'OpenIDConnectServer.1.RegistrationDetails':
                'bearer initial-token',
            'OpenIDConnectServer.1.HttpsCertificate': _OIDC_CERTIFICATE,
        }, target='System')
        mock_get_attrs.assert_called_once_with(mock.ANY, target='System')
        self.assertEqual({'provider_index': 1, 'previous_sequence': '3',
                          'deadline': 1600.0,
                          'discovery_url': 'https://idp/.well-known/'
                                           'openid-configuration',
                          'certificate_sha256': _OIDC_FINGERPRINT},
                         info['oidc_registration'])
        return result, info

    def test_set_oidc_config_abortable(self):
        method = drac_mgmt.DracRedfishManagement.set_oidc_config
        self.assertTrue(method._is_clean_step)
        self.assertTrue(method._clean_step_abortable)
        self.assertTrue(method._is_service_step)
        self.assertTrue(method._service_step_abortable)

    def test_set_oidc_config_clean(self):
        result, info = self._test_set_oidc_config()
        self.assertEqual(states.CLEANWAIT, result)
        self.assertTrue(info['cleaning_polling'])
        self.assertTrue(info['skip_current_clean_step'])

    def test_set_oidc_config_service(self):
        result, info = self._test_set_oidc_config(step_type='service')
        self.assertEqual(states.SERVICEWAIT, result)
        self.assertTrue(info['servicing_polling'])
        self.assertTrue(info['skip_current_service_step'])

    @mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                       return_value=1000.0)
    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    @mock.patch.object(drac_mgmt.drac_utils, 'get_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_from_config(self, mock_get_attrs,
                                         mock_set_attrs, mock_time):
        cert_path = self._write_certificate(_OIDC_CERTIFICATE)
        self.config(oidc_discovery_url='https://idp/.well-known/'
                                       'openid-configuration',
                    oidc_initial_access_token='configured-token',
                    oidc_https_certificate_file=cert_path,
                    group='drac')
        mock_get_attrs.return_value = {}
        step = {'interface': 'management', 'step': 'set_oidc_config'}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.node.service_step = step
            result = task.driver.management.set_oidc_config(
                task, name='corp-sso')
            info = task.node.driver_internal_info
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'OpenIDConnectServer.1.Enabled': '1',
            'OpenIDConnectServer.1.Name': 'corp-sso',
            'OpenIDConnectServer.1.DiscoveryURL':
                'https://idp/.well-known/openid-configuration',
            'OpenIDConnectServer.1.RegistrationDetails':
                'bearer configured-token',
            'OpenIDConnectServer.1.HttpsCertificate': _OIDC_CERTIFICATE,
        }, target='System')
        self.assertEqual(states.SERVICEWAIT, result)
        self.assertEqual({'provider_index': 1, 'previous_sequence': None,
                          'deadline': 1600.0,
                          'discovery_url': 'https://idp/.well-known/'
                                           'openid-configuration',
                          'certificate_sha256': _OIDC_FINGERPRINT},
                         info['oidc_registration'])

    @mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                       return_value=1000.0)
    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    @mock.patch.object(drac_mgmt.drac_utils, 'get_dell_attributes',
                       autospec=True)
    def _test_set_oidc_config_no_certificate(self, mock_get_attrs,
                                             mock_set_attrs, mock_time,
                                             **kwargs):
        self.config(oidc_discovery_url='https://idp/.well-known/'
                                       'openid-configuration',
                    oidc_initial_access_token='configured-token',
                    group='drac')
        mock_get_attrs.return_value = {}
        step = {'interface': 'management', 'step': 'set_oidc_config'}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.node.service_step = step
            result = task.driver.management.set_oidc_config(task, **kwargs)
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'OpenIDConnectServer.1.Enabled': '1',
            'OpenIDConnectServer.1.Name': 'SSO',
            'OpenIDConnectServer.1.DiscoveryURL':
                'https://idp/.well-known/openid-configuration',
            'OpenIDConnectServer.1.RegistrationDetails':
                'bearer configured-token',
        }, target='System')
        self.assertEqual(states.SERVICEWAIT, result)

    def test_set_oidc_config_certificate_unset(self):
        self._test_set_oidc_config_no_certificate()

    def test_set_oidc_config_certificate_empty_file(self):
        self.config(oidc_https_certificate_file=self._write_certificate(''),
                    group='drac')
        self._test_set_oidc_config_no_certificate()

    def test_set_oidc_config_certificate_file_reread(self):
        cert_path = self._write_certificate(_OIDC_CERTIFICATE)
        self.config(oidc_https_certificate_file=cert_path, group='drac')
        self.assertEqual(_OIDC_CERTIFICATE,
                         drac_mgmt._read_oidc_https_certificate_file())
        with open(cert_path, 'w') as cert_file:
            cert_file.write('updated')
        self.assertEqual('updated',
                         drac_mgmt._read_oidc_https_certificate_file())

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_certificate_file_missing(self, mock_set_attrs):
        self.config(oidc_https_certificate_file=os.path.join(
            self.certificate_dir, 'missing.pem'), group='drac')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(
                exception.InvalidParameterValue,
                'oidc_https_certificate_file',
                task.driver.management.set_oidc_config, task,
                discovery_url='https://idp/.well-known/openid-configuration',
                initial_access_token='token')
        self.assertFalse(mock_set_attrs.called)

    def test_set_oidc_config_certificate_empty_config(self):
        self.config(oidc_https_certificate_file='', group='drac')
        self._test_set_oidc_config_no_certificate()

    def test_set_oidc_config_certificate_blank_argument(self):
        self._test_set_oidc_config_no_certificate(https_certificate='  \n')

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_invalid_certificate(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(
                exception.InvalidParameterValue, 'https_certificate',
                task.driver.management.set_oidc_config, task,
                discovery_url='https://idp/.well-known/openid-configuration',
                initial_access_token='token',
                https_certificate='not a certificate')
        self.assertFalse(mock_set_attrs.called)

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_missing_token(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(
                exception.InvalidParameterValue, 'initial_access_token',
                task.driver.management.set_oidc_config, task,
                discovery_url='https://idp/.well-known/openid-configuration',
                https_certificate=_OIDC_CERTIFICATE)
        self.assertFalse(mock_set_attrs.called)

    def test__certificate_fingerprint(self):
        der = b'der-bytes'
        pem = ssl.DER_cert_to_PEM_cert(der)
        self.assertEqual(hashlib.sha256(der).hexdigest(),
                         drac_mgmt._certificate_fingerprint(pem))
        self.assertRaises(exception.InvalidParameterValue,
                          drac_mgmt._certificate_fingerprint, 'junk')

    def _register(self, **kwargs):
        pem = ssl.DER_cert_to_PEM_cert(b'sent')
        self.node.provision_state = states.CLEANING
        self.node.clean_step = {'interface': 'management',
                                'step': 'set_oidc_config'}
        self.node.save()
        with mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                               autospec=True), \
                mock.patch.object(drac_mgmt.drac_utils,
                                  'get_dell_attributes', autospec=True,
                                  return_value={}):
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=False) as task:
                task.driver.management.set_oidc_config(
                    task, discovery_url='https://dex/x',
                    initial_access_token='t', https_certificate=pem,
                    provider_index=9, **kwargs)
                return task.node.driver_internal_info

    def test_set_oidc_config_pending_fingerprint_not_published(self):
        info = self._register()
        self.assertEqual(hashlib.sha256(b'sent').hexdigest(),
                         info['oidc_registration']['certificate_sha256'])
        self.assertEqual('https://dex/x',
                         info['oidc_registration']['discovery_url'])
        self.assertNotIn('oidc_sso_record', info)

    def test_set_oidc_config_records_overridden_certificate_and_url(self):
        info = self._register(extra_attributes={
            'OpenIDConnectServer.9.HttpsCertificate':
                ssl.DER_cert_to_PEM_cert(b'override'),
            'OpenIDConnectServer.9.DiscoveryURL': 'https://other/dex'})
        self.assertEqual(hashlib.sha256(b'override').hexdigest(),
                         info['oidc_registration']['certificate_sha256'])
        self.assertEqual('https://other/dex',
                         info['oidc_registration']['discovery_url'])

    def test_set_oidc_config_invalidates_only_target_slot_record(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.node.set_driver_internal_info(
                    'oidc_sso_record', {'9': {'old': 'record'},
                                        '2': {'other': 'record'}})
                self.node.save()
                info = self._register(enable_oidc=enabled)
                self.assertEqual({'2': {'other': 'record'}},
                                 info['oidc_sso_record'])

    @mock.patch.object(manager_utils, 'notify_conductor_resume_clean',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_publishes_record(
            self, mock_get, mock_resume):
        self._setup_oidc_wait()
        info = self.node.driver_internal_info['oidc_registration']
        self.node.set_driver_internal_info(
            'oidc_sso_record', {'2': {'other': 'record'}})
        info.update({'certificate_sha256': 'abc',
                     'discovery_url': 'https://dex/x'})
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.save()
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '201',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc()
        self.assertEqual(
            {'2': {'other': 'record'},
             '9': {'certificate_sha256': 'abc',
                   'discovery_url': 'https://dex/x'}},
            info['oidc_sso_record'])

    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_failure_publishes_nothing(
            self, mock_get, mock_error):
        self._setup_oidc_wait()
        info = self.node.driver_internal_info['oidc_registration']
        info['certificate_sha256'] = 'abc'
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.save()
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '401',
               'HTTP Error': 'no', 'Request Status': 'Failed',
               'Sequence': '3'})
        info = self._check_oidc()
        self.assertNotIn('oidc_sso_record', info)
        failure = info['oidc_sso_failure']['9']
        self.assertEqual('abc', failure['certificate_sha256'])
        self.assertEqual(1, failure['attempts'])
        self.assertIn('401', failure['error'])

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_index_and_disable(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            result = task.driver.management.set_oidc_config(
                task, enable_oidc=False, provider_index=2)
            self.assertNotIn('oidc_registration',
                             task.node.driver_internal_info)
        self.assertIsNone(result)
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'OpenIDConnectServer.2.Enabled': '0',
        }, target='System')

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_extra_attributes_override(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            task.driver.management.set_oidc_config(
                task, enable_oidc=False,
                extra_attributes={'OpenIDConnectServer.1.Enabled': 'Disabled',
                                  'OpenIDConnectServer.1.Name': 'old'})
        mock_set_attrs.assert_called_once_with(mock.ANY, {
            'OpenIDConnectServer.1.Enabled': 'Disabled',
            'OpenIDConnectServer.1.Name': 'old',
        }, target='System')

    @mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                       autospec=True)
    def test_set_oidc_config_invalid_provider_index(self, mock_set_attrs):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                task.driver.management.set_oidc_config,
                task, enable_oidc=False, provider_index=17)
        self.assertFalse(mock_set_attrs.called)


    def _oidc_status(self, **status):
        return {'OpenIDConnectServer.9.RegistrationStatus':
                json.dumps(status)}

    def _setup_oidc_wait(self, step_type='clean', deadline=2000.0,
                         previous_sequence='2'):
        step = {'interface': 'management', 'step': 'set_oidc_config'}
        if step_type == 'clean':
            self.node.provision_state = states.CLEANWAIT
            self.node.clean_step = step
        else:
            self.node.provision_state = states.SERVICEWAIT
            self.node.service_step = step
        self.node.set_driver_internal_info('oidc_registration', {
            'provider_index': 9, 'previous_sequence': previous_sequence,
            'certificate_sha256': _OIDC_FINGERPRINT,
            'discovery_url': 'https://dex/x',
            'deadline': deadline})
        self.node.save()

    def _check_oidc(self, now=1000.0):
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=True) as task:
            with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                                   return_value=now):
                self.management._check_oidc_registration(task)
            return task.node.driver_internal_info

    @mock.patch.object(manager_utils, 'notify_conductor_resume_clean',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_success_clean(self, mock_get_attrs,
                                                    mock_resume):
        self._setup_oidc_wait()
        mock_get_attrs.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '201',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc()
        self.assertNotIn('oidc_registration', info)
        mock_resume.assert_called_once_with(mock.ANY)

    @mock.patch.object(manager_utils, 'notify_conductor_resume_service',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_success_service(self, mock_get_attrs,
                                                      mock_resume):
        self._setup_oidc_wait(step_type='service', previous_sequence=None)
        mock_get_attrs.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '201',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc()
        self.assertNotIn('oidc_registration', info)
        mock_resume.assert_called_once_with(mock.ANY)

    @mock.patch.object(manager_utils, 'notify_conductor_resume_clean',
                       autospec=True)
    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_in_progress(self, mock_get_attrs,
                                                  mock_error, mock_resume):
        self._setup_oidc_wait()
        for status in ({'Action': 'register', 'HTTP Status': '201',
                        'Request Status': 'Success', 'Sequence': '2'},
                       {'Action': 'discover', 'HTTP Status': '200',
                        'Request Status': 'Success', 'Sequence': '3'}):
            mock_get_attrs.return_value = self._oidc_status(**status)
            info = self._check_oidc()
            self.assertIn('oidc_registration', info)
        self.assertFalse(mock_resume.called)
        self.assertFalse(mock_error.called)

    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_failed(self, mock_get_attrs,
                                             mock_error):
        self._setup_oidc_wait()
        mock_get_attrs.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '401',
               'HTTP Error': 'invalid initial access token',
               'Request Status': 'Failed', 'Sequence': '3'})
        info = self._check_oidc()
        self.assertNotIn('oidc_registration', info)
        mock_error.assert_called_once_with(mock.ANY, mock.ANY, mock.ANY)
        self.assertIn('invalid initial access token',
                      mock_error.call_args[0][2])

    @mock.patch.object(manager_utils, 'servicing_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_timeout(self, mock_get_attrs,
                                              mock_error):
        self._setup_oidc_wait(step_type='service')
        mock_get_attrs.return_value = self._oidc_status(
            **{'Action': 'discover', 'HTTP Status': '200',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc(now=2000.0)
        self.assertNotIn('oidc_registration', info)
        self.assertNotIn('oidc_sso_record', info)
        mock_error.assert_called_once_with(mock.ANY, mock.ANY, mock.ANY)
        self.assertIn('timed out', mock_error.call_args[0][2])

    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_read_error(self, mock_get_attrs,
                                                 mock_error):
        self._setup_oidc_wait()
        mock_get_attrs.side_effect = exception.RedfishError(error='boom')
        info = self._check_oidc()
        self.assertIn('oidc_registration', info)
        self.assertFalse(mock_error.called)

        info = self._check_oidc(now=2000.0)
        self.assertNotIn('oidc_registration', info)
        mock_error.assert_called_once_with(mock.ANY, mock.ANY, mock.ANY)
        self.assertIn('boom', mock_error.call_args[0][2])

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_stale(self, mock_get_attrs):
        self._setup_oidc_wait()
        self.node.clean_step = {'interface': 'raid',
                                'step': 'create_configuration'}
        self.node.save()
        info = self._check_oidc()
        self.assertNotIn('oidc_registration', info)
        self.assertFalse(mock_get_attrs.called)
        failure = info['oidc_sso_failure']['9']
        self.assertEqual(_OIDC_FINGERPRINT, failure['certificate_sha256'])
        self.assertEqual(1, failure['attempts'])

    def _failure(self, fingerprint='abc', url='https://dex/x', attempts=1):
        return {'certificate_sha256': fingerprint, 'discovery_url': url,
                'attempts': attempts, 'last_failure': 1, 'error': 'old'}

    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_failure_counts_same_certificate(
            self, mock_get, mock_error):
        self._setup_oidc_wait()
        info = self.node.driver_internal_info['oidc_registration']
        info.update({'certificate_sha256': 'abc',
                     'discovery_url': 'https://dex/x'})
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure(attempts=2),
                                 '2': self._failure()})
        self.node.save()
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '401',
               'HTTP Error': 'no', 'Request Status': 'Failed',
               'Sequence': '3'})
        info = self._check_oidc()
        self.assertEqual(3, info['oidc_sso_failure']['9']['attempts'])
        self.assertEqual(1, info['oidc_sso_failure']['2']['attempts'])

    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_failure_new_certificate_resets_count(
            self, mock_get, mock_error):
        self._setup_oidc_wait()
        info = self.node.driver_internal_info['oidc_registration']
        info.update({'certificate_sha256': 'new',
                     'discovery_url': 'https://dex/x'})
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure('old', attempts=5)})
        self.node.save()
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '401',
               'HTTP Error': 'no', 'Request Status': 'Failed',
               'Sequence': '3'})
        info = self._check_oidc()
        self.assertEqual('new', info['oidc_sso_failure']['9']
                         ['certificate_sha256'])
        self.assertEqual(1, info['oidc_sso_failure']['9']['attempts'])

    @mock.patch.object(manager_utils, 'servicing_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_timeout_records_failure(
            self, mock_get_attrs, mock_error):
        self._setup_oidc_wait(step_type='service')
        info = self.node.driver_internal_info['oidc_registration']
        info['certificate_sha256'] = 'abc'
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.save()
        mock_get_attrs.return_value = self._oidc_status(
            **{'Action': 'discover', 'HTTP Status': '200',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc(now=2000.0)
        self.assertIn('timed out', info['oidc_sso_failure']['9']['error'])

    @mock.patch.object(manager_utils, 'notify_conductor_resume_clean',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_success_clears_failure(
            self, mock_get, mock_resume):
        self._setup_oidc_wait()
        info = self.node.driver_internal_info['oidc_registration']
        info.update({'certificate_sha256': 'abc',
                     'discovery_url': 'https://dex/x'})
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure(),
                                 '2': self._failure()})
        self.node.save()
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '201',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc()
        self.assertEqual(['2'], list(info['oidc_sso_failure']))

    def test_set_oidc_config_apply_error_records_failure(self):
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure(
                hashlib.sha256(b'sent').hexdigest(), 'https://dex/x', 2)})
        self.node.save()
        pem = ssl.DER_cert_to_PEM_cert(b'sent')
        with mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                               autospec=True,
                               side_effect=exception.RedfishError(
                                   error='patch rejected')):
            with mock.patch.object(drac_mgmt.drac_utils,
                                   'get_dell_attributes', autospec=True,
                                   return_value={}):
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.assertRaises(
                        exception.RedfishError,
                        task.driver.management.set_oidc_config,
                        task, discovery_url='https://dex/x',
                        initial_access_token='t', https_certificate=pem,
                        provider_index=9)
        self.node.refresh()
        failure = self.node.driver_internal_info['oidc_sso_failure']['9']
        self.assertEqual(3, failure['attempts'])
        self.assertIn('patch rejected', failure['error'])

    def test_set_oidc_config_disable_clears_failure(self):
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure(), '2': self._failure()})
        self.node.save()
        info = self._register(enable_oidc=False)
        self.assertEqual(['2'], list(info['oidc_sso_failure']))

    @mock.patch.object(task_manager, 'acquire', autospec=True)
    def test__clear_oidc_registration_aborted(self, mock_acquire):
        self._setup_oidc_wait()
        # Aborting wipes the current step and leaves the wait state.
        self.node.clean_step = None
        self.node.provision_state = states.CLEANFAIL
        self.node.save()
        mock_manager = mock.Mock()
        mock_manager.iter_nodes.return_value = [
            (self.node.uuid, 'idrac', '', self.node.driver_internal_info)]
        task = mock.Mock(node=self.node,
                         driver=mock.Mock(management=self.management))
        mock_acquire.return_value = mock.MagicMock(
            __enter__=mock.MagicMock(return_value=task))

        self.management._clear_oidc_registration_aborted(
            mock_manager, self.context)

        task.upgrade_lock.assert_called_once_with()
        self.node.refresh()
        self.assertNotIn('oidc_registration', self.node.driver_internal_info)
        self.assertNotIn('oidc_sso_record', self.node.driver_internal_info)
        self.assertEqual(
            1, self.node.driver_internal_info['oidc_sso_failure']['9']
            ['attempts'])
        filters = mock_manager.iter_nodes.call_args[1]['filters']
        self.assertEqual({states.CLEANFAIL, states.SERVICEFAIL},
                         filters['provision_state_in'])

    def test_set_oidc_config_persists_before_patch(self):
        self.node.set_driver_internal_info(
            'oidc_sso_record', {'9': {'old': 'record'}})
        self.node.save()
        saved = {}

        def patch(task, attributes, target):
            # The conductor may stop right after the PATCH.
            node = objects.Node.get_by_uuid(self.context, self.node.uuid)
            saved.update(node.driver_internal_info)

        with mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                               autospec=True, side_effect=patch):
            self._register_with_patch()
        self.assertEqual({}, saved['oidc_sso_record'])
        self.assertEqual(9, saved['oidc_registration']['provider_index'])

    def _register_with_patch(self, **kwargs):
        """Run set_oidc_config for slot 9 with the PATCH already mocked."""
        pem = ssl.DER_cert_to_PEM_cert(b'sent')
        self.node.provision_state = states.CLEANING
        self.node.clean_step = {'interface': 'management',
                                'step': 'set_oidc_config'}
        self.node.save()
        with mock.patch.object(drac_mgmt.drac_utils, 'get_dell_attributes',
                               autospec=True, return_value={}):
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=False) as task:
                task.driver.management.set_oidc_config(
                    task, discovery_url='https://dex/x',
                    initial_access_token='t', https_certificate=pem,
                    provider_index=9, **kwargs)
                return task.node.driver_internal_info

    def test_set_oidc_config_counts_superseded_registration(self):
        # The previous attempt failed before the cleanup periodic ran.
        self.node.set_driver_internal_info('oidc_registration', {
            'provider_index': 9, 'previous_sequence': '1', 'deadline': 1.0,
            'certificate_sha256': 'old', 'discovery_url': 'https://dex/x'})
        self.node.save()
        info = self._register()
        failure = info['oidc_sso_failure']['9']
        self.assertEqual('old', failure['certificate_sha256'])
        self.assertEqual(1, failure['attempts'])
        self.assertIn('superseded', failure['error'])
        self.assertEqual(hashlib.sha256(b'sent').hexdigest(),
                         info['oidc_registration']['certificate_sha256'])

    def test_set_oidc_config_apply_error_drops_registration(self):
        with mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                               autospec=True,
                               side_effect=exception.RedfishError(
                                   error='patch rejected')):
            self.assertRaises(exception.RedfishError,
                              self._register_with_patch)
        self.node.refresh()
        info = self.node.driver_internal_info
        self.assertNotIn('oidc_registration', info)
        self.assertEqual(1, info['oidc_sso_failure']['9']['attempts'])

    def test_set_oidc_config_disable_error_keeps_failure(self):
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure()})
        self.node.set_driver_internal_info(
            'oidc_sso_record', {'9': {'old': 'record'}})
        self.node.save()
        with mock.patch.object(drac_mgmt.drac_utils, 'set_dell_attributes',
                               autospec=True,
                               side_effect=exception.RedfishError(
                                   error='patch rejected')):
            self.assertRaises(exception.RedfishError,
                              self._register_with_patch, enable_oidc=False)
        self.node.refresh()
        info = self.node.driver_internal_info
        # The slot may hold anything now, so the record is gone, but the
        # failure history stays for backoff.
        self.assertEqual({}, info['oidc_sso_record'])
        self.assertEqual(self._failure(), info['oidc_sso_failure']['9'])

    @mock.patch.object(manager_utils, 'notify_conductor_resume_service',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_success_without_certificate(
            self, mock_get, mock_resume):
        self._setup_oidc_wait(step_type='service')
        info = self.node.driver_internal_info['oidc_registration']
        info['certificate_sha256'] = None
        self.node.set_driver_internal_info('oidc_registration', info)
        self.node.set_driver_internal_info(
            'oidc_sso_failure', {'9': self._failure()})
        self.node.save()
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '201',
               'Request Status': 'Success', 'Sequence': '3'})
        info = self._check_oidc()
        # The certificate the iDRAC holds is unknown, so nothing is
        # recorded; the earlier failure is cleared.
        self.assertNotIn('oidc_sso_record', info)
        self.assertEqual({}, info['oidc_sso_failure'])
        mock_resume.assert_called_once_with(mock.ANY)

    @mock.patch.object(drac_mgmt.LOG, 'exception', autospec=True)
    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_unexpected_read_error(
            self, mock_get_attrs, mock_error, mock_log):
        self._setup_oidc_wait()
        mock_get_attrs.side_effect = ValueError('bad body')
        info = self._check_oidc()
        self.assertIn('oidc_registration', info)
        self.assertFalse(mock_error.called)
        info = self._check_oidc(now=2000.0)
        self.assertNotIn('oidc_registration', info)
        self.assertIn('bad body', mock_error.call_args[0][2])
        self.assertIn('bad body', info['oidc_sso_failure']['9']['error'])
        self.assertEqual(2, mock_log.call_count)

    @mock.patch.object(manager_utils, 'cleaning_error_handler',
                       autospec=True)
    @mock.patch.object(manager_utils, 'notify_conductor_resume_clean',
                       autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test__check_oidc_registration_rechecks_after_lock(
            self, mock_get, mock_resume, mock_error):
        mock_get.return_value = self._oidc_status(
            **{'Action': 'register', 'HTTP Status': '201',
               'Request Status': 'Success', 'Sequence': '3'})
        newer = {'provider_index': 9, 'previous_sequence': '3',
                 'deadline': 5000.0}
        changes = {
            'aborted': lambda node: setattr(node, 'provision_state',
                                            states.CLEANFAIL),
            'other_step': lambda node: setattr(
                node, 'clean_step', {'step': 'other_step'}),
            'newer': lambda node: node.set_driver_internal_info(
                'oidc_registration', newer),
        }
        real_upgrade = task_manager.TaskManager.upgrade_lock
        for name, change in changes.items():
            with self.subTest(change=name):
                self._setup_oidc_wait()

                def upgrade(task, *args, change=change, **kwargs):
                    node = objects.Node.get_by_uuid(self.context,
                                                    self.node.uuid)
                    change(node)
                    node.save()
                    real_upgrade(task, *args, **kwargs)

                with mock.patch.object(task_manager.TaskManager,
                                       'upgrade_lock', autospec=True,
                                       side_effect=upgrade):
                    info = self._check_oidc()
                self.assertNotIn('oidc_sso_record', info)
                self.assertNotIn('oidc_sso_failure', info)
                self.assertIn('oidc_registration', info)
        self.assertFalse(mock_resume.called)
        self.assertFalse(mock_error.called)

    @mock.patch.object(task_manager, 'acquire', autospec=True)
    def test__clear_oidc_registration_aborted_rechecks_after_lock(
            self, mock_acquire):
        newer = {'provider_index': 9, 'previous_sequence': '3',
                 'deadline': 5000.0}
        for name in ('retried', 'newer'):
            with self.subTest(change=name):
                self._setup_oidc_wait()
                self.node.clean_step = None
                self.node.provision_state = states.CLEANFAIL
                self.node.save()
                observed = objects.Node.get_by_uuid(self.context,
                                                    self.node.uuid)
                mock_manager = mock.Mock()
                mock_manager.iter_nodes.return_value = [
                    (self.node.uuid, 'idrac', '',
                     observed.driver_internal_info)]
                task = mock.Mock(node=observed,
                                 driver=mock.Mock(management=self.management))

                def upgrade(name=name, task=task):
                    # A retry moves the node on before the lock is taken.
                    node = objects.Node.get_by_uuid(self.context,
                                                    self.node.uuid)
                    if name == 'retried':
                        node.provision_state = states.CLEANWAIT
                    node.set_driver_internal_info('oidc_registration', newer)
                    node.save()
                    task.node = node

                task.upgrade_lock.side_effect = upgrade
                mock_acquire.return_value = mock.MagicMock(
                    __enter__=mock.MagicMock(return_value=task))
                self.management._clear_oidc_registration_aborted(
                    mock_manager, self.context)
                self.node.refresh()
                self.assertEqual(newer, self.node.driver_internal_info[
                    'oidc_registration'])
                self.assertNotIn('oidc_sso_failure',
                                 self.node.driver_internal_info)

    @mock.patch.object(task_manager, 'acquire', autospec=True)
    def test__query_oidc_registration_status(self, mock_acquire):
        driver_internal_info = {'oidc_registration': {
            'provider_index': 9, 'previous_sequence': None,
            'deadline': 2000.0}}
        mock_manager = mock.Mock()
        mock_manager.iter_nodes.return_value = [
            (self.node.uuid, 'idrac', '', driver_internal_info)]
        task = mock.Mock(node=self.node,
                         driver=mock.Mock(management=self.management))
        mock_acquire.return_value = mock.MagicMock(
            __enter__=mock.MagicMock(return_value=task))
        self.management._check_oidc_registration = mock.Mock()

        self.management._query_oidc_registration_status(
            mock_manager, self.context)

        self.management._check_oidc_registration.assert_called_once_with(
            task)
        filters = mock_manager.iter_nodes.call_args[1]['filters']
        self.assertEqual({states.CLEANWAIT, states.SERVICEWAIT},
                         filters['provision_state_in'])

    def test_select_tenant_slot(self):
        select = drac_mgmt._select_tenant_slot
        self.assertEqual(9, select({'Users.6.UserName': '',
                                   'Users.9.UserName': 'tenant'}, 'tenant'))
        self.assertEqual(9, select({'Users.6.UserName': '',
                                   'Users.9.UserName': 'Tenant'}, 'tenant'))
        self.assertEqual(7, select({'Users.6.UserName': 'another-tenant',
                                   'Users.7.UserName': ''}, 'tenant'))
        self.assertEqual(16, select({'Users.16.UserName': ''}, 'tenant'))
        for current in ({}, {'Users.5.UserName': ''},
                        {'Users.2.UserName': 'tenant'},
                        {'Users.%d.UserName' % slot: 'occupied'
                         for slot in range(6, 17)}):
            with self.subTest(current=current):
                self.assertRaisesRegex(exception.InvalidParameterValue,
                                       'No free tenant user slot',
                                       select, current, 'tenant')

    _TENANT_MASTER = 'tenant-master-$name-${literal}-0123456789abcdef'
    _TENANT_PROJECT = '3f1c9a7d52e4b6801234567890abcdef'

    def _tenant_credentials(self):
        """Lease the node to the test project and configure its master key."""
        path = os.path.join(self.certificate_dir, 'tenant-master')
        with open(path, 'w', encoding='utf-8', newline='') as master_file:
            master_file.write(self._TENANT_MASTER)
        self.config(tenant_master_key_file=path, group='drac')
        self.node.lessee = self._TENANT_PROJECT
        self.node.save()
        credentials = tenant_user.derive_credentials(self._TENANT_MASTER,
                                                     self._TENANT_PROJECT)
        self.tenant_username = credentials['username']
        self.tenant_password = credentials['password']
        return path

    def test_derive_tenant_credentials(self):
        self._tenant_credentials()
        expected = tenant_user.derive_credentials(self._TENANT_MASTER,
                                                  self._TENANT_PROJECT)
        self.assertEqual(expected,
                         drac_mgmt._derive_tenant_credentials(self.node))
        # The owner is never used, even when it is set.
        self.node.owner = '0123456789abcdef0123456789abcdef'
        self.assertEqual(expected,
                         drac_mgmt._derive_tenant_credentials(self.node))

    def test_derive_tenant_credentials_invalid(self):
        path = self._tenant_credentials()
        # An owner alone, often the infrastructure project, is not enough.
        self.node.lessee = None
        self.node.owner = self._TENANT_PROJECT
        self.assertRaisesRegex(exception.InvalidParameterValue,
                               'no lessee project',
                               drac_mgmt._derive_tenant_credentials,
                               self.node)
        self.node.lessee = 'not-a-project'
        self.assertRaisesRegex(exception.InvalidParameterValue,
                               'must be a UUID',
                               drac_mgmt._derive_tenant_credentials,
                               self.node)
        self.node.lessee = self._TENANT_PROJECT
        with open(path, 'w', encoding='utf-8') as master_file:
            master_file.write('private-but-too-short')
        exc = self.assertRaises(exception.InvalidParameterValue,
                                drac_mgmt._derive_tenant_credentials,
                                self.node)
        self.assertNotIn('private', str(exc))
        with open(path, 'wb') as master_file:
            master_file.write(b'private\xffvalue')
        exc = self.assertRaises(exception.InvalidParameterValue,
                                drac_mgmt._derive_tenant_credentials,
                                self.node)
        self.assertIn('does not contain valid UTF-8', str(exc))
        self.assertNotIn('private', str(exc))
        for missing in (None, '/nonexistent/tenant-master'):
            with self.subTest(path=missing):
                self.config(tenant_master_key_file=missing, group='drac')
                self.assertRaisesRegex(exception.InvalidParameterValue,
                                       'tenant_master_key_file',
                                       drac_mgmt._derive_tenant_credentials,
                                       self.node)

    def _tenant_conf(self, conn, existing=False, role_name='Tenant',
                     is_predefined=False):
        role_uri = '/redfish/v1/AccountService/Roles/' + role_name
        responses = [
            mock.Mock(**{'json.return_value': {
                'Roles': {'@odata.id': '/redfish/v1/AccountService/Roles'}}}),
            mock.Mock(**{'json.return_value': {'Members': [
                {'@odata.id': role_uri}] if existing else []}}),
            mock.Mock(**{'json.return_value': {
                'AssignedPrivileges': ['Login', 'ConfigureComponents'],
                'OemPrivileges': ['AccessVirtualConsole']}}),
        ]
        if existing:
            responses.insert(2, mock.Mock(**{'json.return_value': {
                'RoleId': role_name,
                'IsPredefined': is_predefined}}))
        conn.get.side_effect = responses
        conn.post.return_value = mock.Mock(
            headers={}, **{'json.side_effect': ValueError('no body')})
        return role_uri

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_create_and_update(
            self, get_system, set_attributes, get_attributes):
        self._tenant_credentials()
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        conn = system._conn
        settings = {'AssignedPrivileges': ['Login', 'ConfigureComponents'],
                    'OemPrivileges': ['AccessVirtualConsole']}
        attributes = {
            'Users.6.Enable': 'Enabled',
            'Users.6.Role': 'Tenant',
            'Users.6.IpmiLanPrivilege': 'No Access',
            'Users.6.IpmiSerialPrivilege': 'No Access',
            'Users.6.SolEnable': 'Disabled',
            'Users.6.ProtocolEnable': 'Disabled',
            'Users.6.EnableSNMPv3Passphrase': 'Disabled',
        }
        for existing, role_name in ((False, 'Tenant'), (True, 'CustomTenant')):
            with self.subTest(existing=existing, role_name=role_name):
                attributes['Users.6.Role'] = role_name
                slot = 9 if existing else 6
                selected = {key.replace('Users.6.', 'Users.%d.' % slot): value
                            for key, value in attributes.items()}
                get_attributes.return_value = {
                    'Users.6.UserName': '',
                    'Users.%d.UserName' % slot: self.tenant_username,
                    **selected}
                conn.reset_mock()
                set_attributes.reset_mock()
                role_uri = self._tenant_conf(
                    conn, existing=existing, role_name=role_name)
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.management.configure_tenant_user(
                        task, role_name=role_name,
                        privileges=settings['AssignedPrivileges'],
                        oem_privileges=settings['OemPrivileges'])
                    set_attributes.assert_has_calls([
                        mock.call(task, {
                            'Users.%d.UserName' % slot: self.tenant_username,
                            'Users.%d.Password' % slot: self.tenant_password,
                        }, target='iDRAC'),
                        mock.call(task, selected, target='iDRAC'),
                    ])
                if existing:
                    conn.patch.assert_called_once_with(role_uri, data=settings)
                    conn.post.assert_not_called()
                else:
                    conn.post.assert_called_once_with(
                        '/redfish/v1/AccountService/Roles',
                        data={'RoleId': role_name, **settings})
                    conn.patch.assert_not_called()
                self.node.refresh()
                self.assertEqual({}, self.node.extra)
                self.assertNotIn(self.tenant_password, str(
                    self.node.driver_internal_info))

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_invalid_input(
            self, get_system, set_attrs, get_attrs):
        valid = {'role_name': 'Tenant',
                 'privileges': ['Login'], 'oem_privileges': []}
        cases = [{'privileges': 'Login'}, {'privileges': []},
                 {'oem_privileges': [1]}]
        cases += [dict(role_name=name) for name in (
            None, '', '   ', 123, 'Tenant/Admin', 'Tenant.Admin',
            'Tenant Admin', 'Tenant\n', 'T\u00e9nant', 'Administrator',
            'Operator', 'ReadOnly', 'administrator', 'OPERATOR', 'readonly')]
        self._tenant_credentials()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                TypeError, self.management.configure_tenant_user, task,
                privileges=['Login'], oem_privileges=[])
            for changes in cases:
                with self.subTest(changes=changes):
                    self.assertRaises(
                        exception.InvalidParameterValue,
                        self.management.configure_tenant_user,
                        task, **(valid | changes))
            task.node.lessee = None
            self.assertRaises(
                exception.InvalidParameterValue,
                self.management.configure_tenant_user, task, **valid)
        get_system.assert_not_called()
        set_attrs.assert_not_called()
        get_attrs.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_predefined_role(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        get_attrs.return_value = {'Users.6.UserName': '',
                                  'Users.6.Role': 'ReadOnly'}
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        conn = system._conn
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for role_name in ('Administrator', 'VendorBuiltIn'):
                with self.subTest(role_name=role_name):
                    self._tenant_conf(conn, existing=True, role_name=role_name,
                                      is_predefined=True)
                    self.assertRaises(
                        exception.InvalidParameterValue,
                        self.management.configure_tenant_user, task,
                        role_name=role_name,
                        privileges=['Login'], oem_privileges=[])
        conn.patch.assert_not_called()
        conn.post.assert_not_called()
        set_attrs.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_role_failure(
            self, get_system, get_attrs, set_attrs):
        self._tenant_credentials()
        get_attrs.return_value = {'Users.6.UserName': '',
                                  'Users.6.Role': 'None'}
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        self._tenant_conf(system._conn)
        system._conn.post.side_effect = sushy.exceptions.SushyError(
            message='Invalid privilege: UnsupportedPrivilege')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            exc = self.assertRaises(
                exception.RedfishError,
                self.management.configure_tenant_user, task,
                role_name='Tenant',
                privileges=['Login'], oem_privileges=[])
        self.assertIn('Invalid privilege: UnsupportedPrivilege', str(exc))
        set_attrs.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_readback_failure(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            # A role readback with broader privileges stops account creation.
            self._tenant_conf(system._conn)
            get_attrs.return_value = {'Users.6.UserName': '',
                                      'Users.6.Role': 'None'}
            self.assertRaises(
                exception.RedfishError,
                self.management.configure_tenant_user, task,
                role_name='Tenant',
                privileges=['Login'], oem_privileges=[])
            set_attrs.assert_not_called()
            # Incomplete account readback also fails the step.
            self._tenant_conf(system._conn)
            get_attrs.side_effect = [
                {'Users.6.UserName': '', 'Users.6.Role': 'None'}, {}]
            self.assertRaises(
                exception.RedfishError,
                self.management.configure_tenant_user, task,
                role_name='Tenant',
                privileges=['Login', 'ConfigureComponents'],
                oem_privileges=['AccessVirtualConsole'])
            self.assertEqual(2, set_attrs.call_count)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_no_free_slot(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        get_attrs.return_value = {'Users.6.UserName': 'someone-else',
                                  'Users.6.Privilege': 0}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                self.management.configure_tenant_user, task,
                role_name='Tenant', privileges=['Login'],
                oem_privileges=[])
        set_attrs.assert_not_called()
        get_system.assert_not_called()

    def test_created_role_uri(self):
        roles = '/redfish/v1/AccountService/Roles'
        built = mock.Mock(headers={},
                          **{'json.side_effect': ValueError('no body')})
        for response, expected in (
                (mock.Mock(headers={
                    'Location': 'https://10.0.0.1' + roles + '/Custom'}),
                 roles + '/Custom'),
                (mock.Mock(headers={'Location': roles + '/Custom'}),
                 roles + '/Custom'),
                (mock.Mock(headers={}, **{'json.return_value': {
                    '@odata.id': roles + '/Custom'}}),
                 roles + '/Custom'),
                (mock.Mock(headers={}, **{'json.return_value': {}}),
                 roles + '/Tenant'),
                (built, roles + '/Tenant')):
            with self.subTest(response=response):
                self.assertEqual(expected, drac_mgmt._created_role_uri(
                    response, roles + '/', 'Tenant'))

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_role_reads_back_created_uri(
            self, get_system, set_attrs):
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        conn = system._conn
        self._tenant_conf(conn)
        conn.post.return_value = mock.Mock(headers={
            'Location': '/redfish/v1/AccountService/Roles/Custom-1'})
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            drac_mgmt._configure_tenant_role(
                task, 'Tenant', ['Login', 'ConfigureComponents'],
                ['AccessVirtualConsole'])
        conn.get.assert_called_with(
            '/redfish/v1/AccountService/Roles/Custom-1')

    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_role_repeated_runs(self, get_system):
        service_uri = '/redfish/v1/AccountService'
        roles_uri = service_uri + '/Roles'
        role_uri = roles_uri + '/Custom-1'
        system = get_system.return_value
        system.root.json = {'AccountService': {'@odata.id': service_uri}}
        conn = system._conn
        settings = {'AssignedPrivileges': ['Login'], 'OemPrivileges': []}
        role = {'RoleId': 'Tenant', 'IsPredefined': False, **settings}
        conn.get.side_effect = [
            mock.Mock(**{'json.return_value': body}) for body in (
                {'Roles': {'@odata.id': roles_uri}},
                {'Members': []},
                role,
                {'Roles': {'@odata.id': roles_uri}},
                {'Members': [{'@odata.id': role_uri}]},
                role,
                role,
            )]
        conn.post.return_value = mock.Mock(headers={'Location': role_uri})
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for _ in range(2):
                drac_mgmt._configure_tenant_role(
                    task, 'Tenant', settings['AssignedPrivileges'],
                    settings['OemPrivileges'])
        conn.post.assert_called_once_with(
            roles_uri, data={'RoleId': 'Tenant', **settings})
        conn.patch.assert_called_once_with(role_uri, data=settings)

    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_role_missing_is_predefined(self, get_system):
        # A role that omits IsPredefined is treated as a custom role.
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        conn = system._conn
        role_uri = self._tenant_conf(conn, existing=True)
        responses = list(conn.get.side_effect)
        responses[2] = mock.Mock(**{'json.return_value': {'RoleId': 'tenant'}})
        conn.get.side_effect = responses
        settings = {'AssignedPrivileges': ['Login', 'ConfigureComponents'],
                    'OemPrivileges': ['AccessVirtualConsole']}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            drac_mgmt._configure_tenant_role(
                task, 'Tenant', settings['AssignedPrivileges'],
                settings['OemPrivileges'])
        conn.patch.assert_called_once_with(role_uri, data=settings)
        conn.post.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_replaces_other_project(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        # Every slot is taken: operator accounts are kept and the previous
        # project's account is removed to make room.
        current = {'Users.%d.UserName' % slot: 'ops-%d' % slot
                   for slot in range(6, 17)}
        current['Users.7.UserName'] = 't-aaaaaaaaaaaa'
        current['Users.7.Privilege'] = 505
        attributes = {
            'Users.7.Enable': 'Enabled',
            'Users.7.IpmiLanPrivilege': 'No Access',
            'Users.7.IpmiSerialPrivilege': 'No Access',
            'Users.7.SolEnable': 'Disabled',
            'Users.7.ProtocolEnable': 'Disabled',
            'Users.7.EnableSNMPv3Passphrase': 'Disabled',
            'Users.7.Privilege': 1,
        }
        removed = {**current, 'Users.7.UserName': ''}
        get_attrs.side_effect = [
            current,
            # Removal readback, then fresh attributes for slot selection.
            removed,
            removed,
            {**current, 'Users.7.UserName': self.tenant_username,
             **attributes},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_tenant_user(
                task, role_name='Tenant', privileges=['Login'],
                oem_privileges=[])
            self.assertEqual([
                mock.call(task, {'Users.7.Enable': 'Disabled'},
                          target='iDRAC'),
                mock.call(task, {'Users.7.UserName': ''}, target='iDRAC'),
                mock.call(task, {
                    'Users.7.UserName': self.tenant_username,
                    'Users.7.Password': self.tenant_password,
                }, target='iDRAC'),
                mock.call(task, attributes, target='iDRAC'),
            ], set_attrs.call_args_list)
        get_system.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_tenant_user_removes_duplicates(
            self, set_attrs, get_attrs):
        self._tenant_credentials()
        current = {'Users.6.UserName': self.tenant_username,
                   'Users.6.Privilege': 1,
                   'Users.9.UserName': self.tenant_username,
                   'Users.9.Privilege': 511}
        attributes = {
            'Users.6.Enable': 'Enabled',
            'Users.6.IpmiLanPrivilege': 'No Access',
            'Users.6.IpmiSerialPrivilege': 'No Access',
            'Users.6.SolEnable': 'Disabled',
            'Users.6.ProtocolEnable': 'Disabled',
            'Users.6.EnableSNMPv3Passphrase': 'Disabled',
            'Users.6.Privilege': 1,
        }
        removed = {**current, 'Users.9.UserName': ''}
        get_attrs.side_effect = [
            current,
            # Removal readback, then fresh attributes for slot selection.
            removed,
            removed,
            {**current, **attributes, 'Users.9.UserName': ''},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_tenant_user(
                task, role_name='Tenant', privileges=['Login'],
                oem_privileges=[])
            self.assertEqual([
                mock.call(task, {'Users.9.Enable': 'Disabled'},
                          target='iDRAC'),
                mock.call(task, {'Users.9.UserName': ''}, target='iDRAC'),
                mock.call(task, {'Users.6.UserName': self.tenant_username,
                                 'Users.6.Password': self.tenant_password},
                          target='iDRAC'),
                mock.call(task, attributes, target='iDRAC'),
            ], set_attrs.call_args_list)

    def test_get_clean_steps_tenant_removal(self):
        task = mock.Mock()
        original = self.management.get_clean_steps(task)
        for key_file, priority in (('/etc/tenant-master', 100), (None, 0)):
            with self.subTest(key_file=key_file):
                self.config(tenant_master_key_file=key_file, group='drac')
                steps = self.management.get_clean_steps(task)
                removal = next(step for step in steps
                               if step['step'] == 'remove_tenant_users')
                self.assertEqual(priority, removal['priority'])
                self.assertFalse(removal['requires_ramdisk'])
                self.assertFalse(removal['abortable'])
                self.assertEqual(
                    [step for step in original
                     if step['step'] != 'remove_tenant_users'],
                    [step for step in steps
                     if step['step'] != 'remove_tenant_users'])
        self.assertEqual(original, self.management.clean_steps)

    def test_configure_tenant_user_step_registration(self):
        task = mock.Mock()
        for get_steps in (self.management.get_deploy_steps,
                          self.management.get_clean_steps,
                          self.management.get_service_steps):
            with self.subTest(get_steps=get_steps.__name__):
                step = next(step for step in get_steps(task)
                            if step['step'] == 'configure_tenant_user')
                self.assertEqual(0, step['priority'])
                self.assertFalse(step['abortable'])
                self.assertEqual({'role_name', 'privileges', 'oem_privileges'},
                                 set(step['argsinfo']))
                self.assertTrue(all(arg['required']
                                    for arg in step['argsinfo'].values()))

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users(self, set_attrs, get_attrs):
        current = {'Users.2.UserName': 'root',
                   'Users.5.UserName': 'uc-abc1234',
                   'Users.6.UserName': 'ops',
                   'Users.8.UserName': 't-aaaaaaaaaaaa',
                   'Users.9.UserName': 't-bbbbbbbbbbbb'}
        get_attrs.side_effect = [
            current,
            {**current, 'Users.8.UserName': '', 'Users.9.UserName': ''},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.remove_tenant_users(task)
            self.assertEqual([
                mock.call(task, {'Users.8.Enable': 'Disabled'},
                          target='iDRAC'),
                mock.call(task, {'Users.8.UserName': ''}, target='iDRAC'),
                mock.call(task, {'Users.9.Enable': 'Disabled'},
                          target='iDRAC'),
                mock.call(task, {'Users.9.UserName': ''}, target='iDRAC'),
            ], set_attrs.call_args_list)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_none(self, set_attrs, get_attrs):
        get_attrs.return_value = {'Users.6.UserName': 'ops',
                                  'Users.7.UserName': ''}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.remove_tenant_users(task)
        set_attrs.assert_not_called()
        get_attrs.assert_called_once()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_readback_failure(self, set_attrs, get_attrs):
        current = {'Users.8.UserName': 't-aaaaaaaaaaaa'}
        get_attrs.side_effect = [current, current]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(exception.RedfishError,
                                   'Tenant accounts remain',
                                   self.management.remove_tenant_users, task)

    _ACCOUNTS_URI = '/redfish/v1/AccountService/Accounts'

    def _account_service(self, get_system, usernames):
        """Fake an iDRAC10 AccountService holding ``usernames`` by slot."""
        system = get_system.return_value
        system.root.json = {
            'AccountService': {'@odata.id': '/redfish/v1/AccountService'}}
        documents = {
            '/redfish/v1/AccountService': {
                'Accounts': {'@odata.id': self._ACCOUNTS_URI}},
            self._ACCOUNTS_URI: {'Members': [
                {'@odata.id': '%s/%d' % (self._ACCOUNTS_URI, slot)}
                for slot in usernames]},
        }
        for slot, username in usernames.items():
            documents['%s/%d' % (self._ACCOUNTS_URI, slot)] = {
                'Id': str(slot), 'UserName': username}
        system._conn.reset_mock()
        system._conn.get.side_effect = lambda uri: mock.Mock(
            json=mock.Mock(return_value=documents[uri]))
        return system._conn

    @staticmethod
    def _deleted_idrac10_slot(slot):
        """Attributes of a slot after DELETE on iDRAC10 1.30.65.51."""
        prefix = 'Users.%d.' % slot
        return {prefix + 'UserName': '', prefix + 'Enable': 'Disabled',
                prefix + 'Role': 'ReadOnly', prefix + 'IPMIKey': '',
                prefix + 'SHA256Password': '',
                prefix + 'SHA256PasswordSalt': ''}

    def test_tenant_slot_reset_remains_idrac10_readonly(self):
        deleted = self._deleted_idrac10_slot(6)
        self.assertFalse(drac_mgmt._tenant_slot_reset_remains(deleted, 6))
        # ReadOnly counts as unused only for a blank, disabled slot.
        for key, value in (('UserName', 't-aaaaaaaaaaaa'),
                           ('Enable', 'Enabled'), ('Role', 'Operator'),
                           ('IPMIKey', 'key'), ('SHA256Password', 'hash')):
            with self.subTest(key=key):
                self.assertTrue(drac_mgmt._tenant_slot_reset_remains(
                    {**deleted, 'Users.6.' + key: value}, 6))

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_remove_tenant_users_idrac10_deletes_accounts(
            self, get_system, set_attrs, get_attrs, execute):
        conn = self._account_service(
            get_system, {6: 't-aaaaaaaaaaaa', 7: 'ops', 8: ''})
        # Slot 8 is blank but still pending from an earlier attempt.
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8])
        self.node.save()
        current = {'Users.6.UserName': 't-aaaaaaaaaaaa',
                   'Users.6.Enable': 'Enabled', 'Users.6.Role': 'Tenant',
                   'Users.6.SHA256Password': 'hash',
                   'Users.7.UserName': 'ops', 'Users.7.Enable': 'Enabled',
                   'Users.7.Role': 'Administrator',
                   'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
                   'Users.8.Role': 'Tenant', 'Users.8.SHA256Password': 'hash'}

        def delete(uri):
            slot = int(uri.rsplit('/', 1)[-1])
            current.update(self._deleted_idrac10_slot(slot))

        conn.delete.side_effect = delete
        get_attrs.side_effect = lambda *args, **kwargs: dict(current)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertIsNone(self.management.remove_tenant_users(task))
        # Only named accounts are disabled before deletion.
        set_attrs.assert_called_once_with(
            mock.ANY, {'Users.6.Enable': 'Disabled'}, target='iDRAC')
        self.assertEqual(
            [mock.call('%s/6' % self._ACCOUNTS_URI),
             mock.call('%s/8' % self._ACCOUNTS_URI)],
            conn.delete.call_args_list)
        execute.assert_not_called()
        self.assertEqual('ops', current['Users.7.UserName'])
        self.assertEqual('Administrator', current['Users.7.Role'])
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_remove_tenant_users_idrac10_retry_skips_deleted_slots(
            self, get_system, set_attrs, get_attrs):
        # An earlier attempt deleted slot 6, then failed on slot 7.
        conn = self._account_service(
            get_system, {6: '', 7: 't-bbbbbbbbbbbb'})
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [6, 7])
        self.node.save()
        current = {**self._deleted_idrac10_slot(6),
                   'Users.7.UserName': 't-bbbbbbbbbbbb',
                   'Users.7.Enable': 'Enabled', 'Users.7.Role': 'Tenant'}
        conn.delete.side_effect = (
            lambda uri: current.update(self._deleted_idrac10_slot(7)))
        get_attrs.side_effect = lambda *args, **kwargs: dict(current)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertIsNone(self.management.remove_tenant_users(task))
        set_attrs.assert_called_once_with(
            mock.ANY, {'Users.7.Enable': 'Disabled'}, target='iDRAC')
        conn.delete.assert_called_once_with('%s/7' % self._ACCOUNTS_URI)
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_remove_tenant_users_idrac10_failures(
            self, get_system, set_attrs, get_attrs):
        named = {'Users.6.UserName': 't-aaaaaaaaaaaa',
                 'Users.6.Enable': 'Enabled', 'Users.6.Role': 'Tenant'}
        deleted = self._deleted_idrac10_slot(6)
        for case, account, readback in (
                ('username', 't-aaaaaaaaaaaa',
                 {'Users.6.UserName': 't-aaaaaaaaaaaa'}),
                ('enabled', 't-aaaaaaaaaaaa', {'Users.6.Enable': 'Enabled'}),
                ('hash', 't-aaaaaaaaaaaa',
                 {'Users.6.SHA256Password': 'hash'}),
                # The account changed owner after the attributes were read.
                ('not_tenant', 'ops', {})):
            with self.subTest(case=case):
                self.node.refresh()
                self.node.del_driver_internal_info(
                    drac_mgmt._TENANT_REMOVAL_PENDING)
                self.node.save()
                conn = self._account_service(get_system, {6: account})
                get_attrs.side_effect = [dict(named),
                                         {**deleted, **readback}]
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.assertRaises(exception.RedfishError,
                                      self.management.remove_tenant_users,
                                      task)
                if case == 'not_tenant':
                    conn.delete.assert_not_called()
                else:
                    conn.delete.assert_called_once_with(
                        '%s/6' % self._ACCOUNTS_URI)
                self.node.refresh()
                self.assertEqual([6], self.node.driver_internal_info[
                    drac_mgmt._TENANT_REMOVAL_PENDING])

    @mock.patch.object(drac_mgmt, '_configure_tenant_role', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_idrac10_deletes_other_project(
            self, get_system, set_attrs, get_attrs, execute, configure_role):
        self._tenant_credentials()
        conn = self._account_service(get_system, {6: 't-aaaaaaaaaaaa'})
        current = {'Users.6.UserName': 't-aaaaaaaaaaaa',
                   'Users.6.Enable': 'Enabled', 'Users.6.Role': 'Tenant'}
        conn.delete.side_effect = (
            lambda uri: current.update(self._deleted_idrac10_slot(6)))
        set_attrs.side_effect = (
            lambda actual_task, values, target: current.update(values))
        get_attrs.side_effect = lambda *args, **kwargs: dict(current)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            # The slot is deleted and reconfigured in the same call.
            self.assertIsNone(self.management.configure_tenant_user(
                task, 'Tenant', ['Login'], []))
        conn.delete.assert_called_once_with('%s/6' % self._ACCOUNTS_URI)
        execute.assert_not_called()
        configure_role.assert_called_once_with(
            mock.ANY, 'Tenant', ['Login'], [])
        self.assertEqual(self.tenant_username, current['Users.6.UserName'])
        self.assertEqual('Tenant', current['Users.6.Role'])
        self.assertEqual('Enabled', current['Users.6.Enable'])
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_mgmt, '_configure_user', autospec=True)
    def test_configure_tenant_user_retries_pending_selected_slot(
            self, configure_user, set_attrs, get_attrs):
        self._tenant_credentials()
        attributes = drac_mgmt._tenant_base_attributes('Users.6.')
        attributes['Users.6.Privilege'] = 1
        # An earlier removal may fail before or after clearing the
        # username. Even an account matching this project finishes its
        # pending removal before the slot is configured again.
        for username in (self.tenant_username, ''):
            with self.subTest(username=username):
                self.node.refresh()
                self.node.set_driver_internal_info(
                    drac_mgmt._TENANT_REMOVAL_PENDING, [6])
                self.node.save()
                set_attrs.reset_mock()
                configure_user.reset_mock()
                partial = {'Users.6.UserName': username,
                           'Users.6.Enable': 'Disabled',
                           'Users.6.Privilege': 511}
                removed = {**partial, 'Users.6.UserName': ''}
                get_attrs.side_effect = [
                    partial, removed, removed,
                    {'Users.6.UserName': self.tenant_username,
                     **attributes}]
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    self.management.configure_tenant_user(
                        task, role_name='Tenant', privileges=['Login'],
                        oem_privileges=[])
                if username:
                    self.assertEqual([
                        mock.call(mock.ANY, {'Users.6.Enable': 'Disabled'},
                                  target='iDRAC'),
                        mock.call(mock.ANY, {'Users.6.UserName': ''},
                                  target='iDRAC')],
                        set_attrs.call_args_list)
                else:
                    # A cleared slot is not written again.
                    set_attrs.assert_not_called()
                configure_user.assert_called_once_with(
                    mock.ANY, 6, self.tenant_username, self.tenant_password,
                    attributes)
                self.node.refresh()
                self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                                 self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_keeps_pending_on_failure(
            self, set_attrs, get_attrs):
        current = {'Users.8.UserName': 't-aaaaaaaaaaaa'}
        get_attrs.side_effect = [current, current]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(exception.RedfishError,
                                   'Tenant accounts remain',
                                   self.management.remove_tenant_users, task)
        self.node.refresh()
        self.assertEqual([8], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])

    @mock.patch.object(drac_mgmt.LOG, 'warning', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_pending_tenant_removal_preserves_operator_account(
            self, set_attrs, get_attrs, warning):
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8])
        self.node.save()
        get_attrs.return_value = {'Users.8.UserName': 'operator'}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.remove_tenant_users(task)
            self.management.remove_tenant_users(task)
        set_attrs.assert_not_called()
        warning.assert_called_once()
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_mgmt, '_configure_user', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_tenant_user_discards_reassigned_pending_slot(
            self, set_attrs, get_attrs, configure_user):
        self._tenant_credentials()
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8])
        self.node.save()
        attributes = drac_mgmt._tenant_base_attributes('Users.6.')
        attributes['Users.6.Privilege'] = 1
        get_attrs.side_effect = [
            {'Users.6.UserName': '', 'Users.6.Privilege': 0,
             'Users.8.UserName': 'ops'},
            {'Users.6.UserName': self.tenant_username, **attributes},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_tenant_user(
                task, role_name='Tenant', privileges=['Login'],
                oem_privileges=[])
            configure_user.assert_called_once_with(
                task, 6, self.tenant_username, self.tenant_password,
                attributes)
        set_attrs.assert_not_called()
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    def test_tenant_slots_skips_non_tenant_pending_slot(self):
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8, 9])
        self.assertEqual([9], drac_mgmt._tenant_slots(
            self.node, {'Users.8.UserName': 'ops', 'Users.9.UserName': ''}))
        # The marker is only rewritten when the next removal is recorded.
        self.assertEqual([8, 9], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])

    def test_same_attribute(self):
        same = drac_mgmt._same_attribute
        self.assertTrue(same(505, '505'))
        self.assertTrue(same(505, '0x1f9'))
        self.assertTrue(same(505, 505))
        self.assertFalse(same(505, 'bogus'))
        self.assertTrue(same('Tenant', 'tenant'))
        self.assertFalse(same(505, 506))

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_idrac9(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        attributes = {
            'Users.6.Enable': 'Enabled',
            'Users.6.Privilege': 505,
            'Users.6.IpmiLanPrivilege': 'No Access',
            'Users.6.IpmiSerialPrivilege': 'No Access',
            'Users.6.SolEnable': 'Disabled',
            'Users.6.ProtocolEnable': 'Disabled',
            'Users.6.EnableSNMPv3Passphrase': 'Disabled',
        }
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for previous in (0, 511):
                with self.subTest(previous=previous):
                    set_attrs.reset_mock()
                    slot = 6 if previous == 0 else 9
                    selected = {
                        key.replace('Users.6.', 'Users.%d.' % slot): value
                        for key, value in attributes.items()}
                    get_attrs.side_effect = [
                        {'Users.6.UserName': 'someone-else',
                         'Users.%d.UserName' % slot: '',
                         'Users.%d.Privilege' % slot: previous},
                        {'Users.%d.UserName' % slot: self.tenant_username,
                         **selected},
                    ]
                    self.management.configure_tenant_user(
                        task, role_name='Tenant',
                        privileges=['Login', 'ConfigureSelf',
                                    'ConfigureComponents'],
                        oem_privileges=['AccessVirtualConsole',
                                        'AccessVirtualMedia', 'ClearLogs',
                                        'ExecuteDebugCommands', 'TestAlerts'])
                    self.assertEqual([
                        mock.call(task, {
                            'Users.%d.UserName' % slot: self.tenant_username,
                            'Users.%d.Password' % slot: self.tenant_password,
                        }, target='iDRAC'),
                        mock.call(task, selected, target='iDRAC'),
                    ], set_attrs.call_args_list)
        get_system.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_idrac9_invalid_privilege(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        get_attrs.return_value = {'Users.6.UserName': '',
                                  'Users.6.Privilege': 0}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for privileges, oem_privileges in (
                    (['Unknown'], []), (['ClearLogs'], []),
                    (['Login'], ['Unknown']), ([], ['ConfigureUsers'])):
                with self.subTest(privileges=privileges,
                                  oem_privileges=oem_privileges):
                    self.assertRaises(
                        exception.InvalidParameterValue,
                        self.management.configure_tenant_user, task,
                        role_name='Tenant', privileges=privileges,
                        oem_privileges=oem_privileges)
        get_system.assert_not_called()
        set_attrs.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_idrac9_readback_failure(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        get_attrs.side_effect = [
            {'Users.6.UserName': '', 'Users.6.Privilege': 0},
            {'Users.6.UserName': self.tenant_username,
             'Users.6.Enable': 'Enabled',
             'Users.6.Privilege': 511, 'Users.6.IpmiLanPrivilege': 'No Access',
             'Users.6.IpmiSerialPrivilege': 'No Access',
             'Users.6.SolEnable': 'Disabled',
             'Users.6.ProtocolEnable': 'Disabled',
             'Users.6.EnableSNMPv3Passphrase': 'Disabled'},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.RedfishError, self.management.configure_tenant_user,
                task, role_name='Tenant',
                privileges=['Login', 'ConfigureSelf', 'ConfigureComponents'],
                oem_privileges=[])
        self.assertEqual(2, set_attrs.call_count)
        get_system.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_unsupported_attributes(
            self, get_system, set_attrs, get_attrs):
        self._tenant_credentials()
        get_attrs.return_value = {'Users.6.UserName': ''}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.RedfishError, self.management.configure_tenant_user,
                task, role_name='Tenant',
                privileges=['Login'], oem_privileges=[])
        get_system.assert_not_called()
        set_attrs.assert_not_called()

    # configure_snmpv3_user tests

    def _snmpv3_conf(self, master='test-master-key-0123456789abcdefgh',
                     username=None, service_tag='ABC1234'):
        readback = mock.patch.object(drac_utils, 'get_dell_attributes',
                                     autospec=True)
        self.snmpv3_readback = readback.start()
        self.addCleanup(readback.stop)

        def applied_attributes(*args, **kwargs):
            attributes = {}
            for call in drac_utils.set_dell_attributes.call_args_list:
                attributes.update(call.args[1])
            return attributes

        self.snmpv3_readback.side_effect = applied_attributes
        self.config(snmpv3_master_key=master, group='drac')
        self.config(snmpv3_username=username, group='drac')
        self.config(data_backend='database', group='inventory')
        if service_tag is not None:
            self.snmpv3_inventory = obj_utils.create_test_inventory(
                self.context, self.node,
                inventory_data={
                    'system_vendor': {'serial_number': service_tag}},
                plugin_data={})

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_records_observed_protocols_only(
            self, mock_set):
        self._snmpv3_conf(username='sl1-monitor')
        self.snmpv3_readback.side_effect = None
        self.snmpv3_readback.return_value = {
            'Users.5.UserName': 'sl1-monitor',
            'Users.5.Enable': 'Enabled',
            'Users.5.ProtocolEnable': 'Enabled',
            'Users.5.EnableSNMPv3Passphrase': 'Enabled',
            'Users.5.AuthenticationProtocol': 'SHA-384',
            'Users.5.PrivacyProtocol': 'AES-256',
            'Users.5.SNMPv3AuthenticationPassphrase': 'must-not-be-saved',
        }
        self.node.extra = {'unrelated': 'preserved'}
        self.node.save()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task, slot=5)
            self.snmpv3_readback.assert_called_once_with(task, target='iDRAC')
        self.node.refresh()
        self.assertEqual({
            'unrelated': 'preserved',
            'snmpv3': {'username': 'sl1-monitor',
                       'auth_protocol': 'SHA-384',
                       'privacy_protocol': 'AES-256'},
        }, self.node.extra)
        # The BMC's readback, rather than the requested SHA/AES, is published.
        self.assertEqual('SHA', mock_set.call_args_list[1].args[1][
            'Users.5.AuthenticationProtocol'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_failed_readback_clears_old_handoff(
            self, mock_set):
        self._snmpv3_conf(username='sl1-monitor')
        self.snmpv3_readback.side_effect = None
        applied = {
            'Users.3.UserName': 'sl1-monitor',
            'Users.3.Enable': 'Enabled',
            'Users.3.ProtocolEnable': 'Enabled',
            'Users.3.EnableSNMPv3Passphrase': 'Enabled',
            'Users.3.AuthenticationProtocol': 'SHA-384',
            'Users.3.PrivacyProtocol': 'AES-256',
        }
        for invalid in ({}, applied | {'Users.3.UserName': 'other-user'},
                        applied | {'Users.3.Enable': 'Disabled'}):
            with self.subTest(readback=invalid):
                self.node.extra = {'unrelated': 'preserved', 'snmpv3': {
                    'username': 'sl1-monitor', 'auth_protocol': 'SHA',
                    'privacy_protocol': 'AES'}}
                self.node.save()
                self.snmpv3_readback.return_value = invalid
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.assertRaises(exception.RedfishError,
                                      self.management.configure_snmpv3_user,
                                      task)
                self.node.refresh()
                self.assertEqual({'unrelated': 'preserved'}, self.node.extra)

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_default_slot(self, mock_set_attrs):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task)
        self.assertEqual(3, mock_set_attrs.call_count)
        attrs = mock_set_attrs.call_args_list[1][0][1]
        self.assertEqual('sl1-monitor',
                         mock_set_attrs.call_args_list[0][0][1][
                             'Users.3.UserName'])
        self.assertEqual(24, len(mock_set_attrs.call_args_list[0][0][1][
            'Users.3.Password']))
        self.assertEqual({'Users.3.EnableSNMPv3Passphrase': 'Enabled'},
                         mock_set_attrs.call_args_list[2][0][1])
        self.assertEqual('Enabled',   attrs['Users.3.Enable'])
        self.assertEqual(1,           attrs['Users.3.Privilege'])
        self.assertEqual('No Access', attrs['Users.3.IpmiLanPrivilege'])
        self.assertEqual('No Access', attrs['Users.3.IpmiSerialPrivilege'])
        self.assertEqual('Disabled',  attrs['Users.3.SolEnable'])
        self.assertEqual('Enabled',   attrs['Users.3.ProtocolEnable'])
        self.assertEqual('SHA',       attrs['Users.3.AuthenticationProtocol'])
        self.assertEqual('AES',    attrs['Users.3.PrivacyProtocol'])
        self.assertIn('Users.3.SNMPv3AuthenticationPassphrase', attrs)
        self.assertIn('Users.3.SNMPv3PrivacyPassphrase', attrs)
        self.assertEqual('iDRAC', mock_set_attrs.call_args[1]['target'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_explicit_slot_and_protocols(
            self, mock_set_attrs):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(
                task, slot=4, auth_protocol='SHA-384', privacy_protocol='AES')
        attrs = mock_set_attrs.call_args_list[1][0][1]
        self.assertIn('Users.4.Enable', attrs)
        self.assertEqual('SHA-384', attrs['Users.4.AuthenticationProtocol'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_username_from_service_tag(
            self, mock_set_attrs):
        self._snmpv3_conf()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task)
        self.assertEqual('uc-abc1234',
                         mock_set_attrs.call_args_list[0][0][1][
                             'Users.3.UserName'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_username_arg_overrides_conf(
            self, mock_set_attrs):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task, username='override')
        self.assertEqual('override',
                         mock_set_attrs.call_args_list[0][0][1][
                             'Users.3.UserName'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_extra_attributes(self, mock_set_attrs):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(
                task, extra_attributes={'SNMP.1.AgentCommunity': 'example'})
        self.assertIn('SNMP.1.AgentCommunity',
                      mock_set_attrs.call_args_list[1][0][1])

    def test_configure_snmpv3_user_bad_slot_too_low(self):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.InvalidParameterValue,
                              self.management.configure_snmpv3_user,
                              task, slot=1)

    def test_configure_snmpv3_user_bad_slot_too_high(self):
        # Slots 6-16 belong to configure_tenant_user.
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for slot in (6, 16, 17):
                with self.subTest(slot=slot):
                    self.assertRaisesRegex(
                        exception.InvalidParameterValue, 'from 3 to 5',
                        self.management.configure_snmpv3_user,
                        task, slot=slot)

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_slot_2_rejected(self, mock_set):
        # Slot 2 holds the factory root account on iDRAC9 and must never be
        # programmed by this step.
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.InvalidParameterValue,
                              self.management.configure_snmpv3_user,
                              task, slot=2)
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_slot_3_accepted(self, mock_set_attrs):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task, slot=3)
        self.assertEqual(3, mock_set_attrs.call_count)
        self.assertEqual('sl1-monitor',
                         mock_set_attrs.call_args_list[0][0][1][
                             'Users.3.UserName'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_partial_inventory(self, mock_set):
        # A present-but-incomplete inventory must raise a clean
        # InvalidParameterValue, not a raw KeyError/TypeError.
        self._snmpv3_conf(username='explicit', service_tag=None)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for inventory_data in ({},
                                   {'system_vendor': {}},
                                   {'system_vendor': {'serial_number': ''}}):
                with self.subTest(inventory_data=inventory_data):
                    obj_utils.create_test_inventory(
                        self.context, self.node,
                        inventory_data=inventory_data, plugin_data={})
                    self.assertRaises(
                        exception.InvalidParameterValue,
                        self.management.configure_snmpv3_user, task)
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_custom_prefix(self, mock_set):
        # A custom prefix changes only the username, not the passphrases.
        master = 'test-master-key-0123456789abcdefgh'
        self._snmpv3_conf(master=master)
        self.config(snmpv3_username_prefix='mon01', group='drac')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task)
        self.assertEqual('mon01-abc1234',
                         mock_set.call_args_list[0][0][1]['Users.3.UserName'])
        attributes = mock_set.call_args_list[1][0][1]
        # Passphrases are derived with the default prefix and must not change.
        expected = snmpv3.derive_credentials(master, 'ABC1234')
        self.assertEqual(expected['auth_passphrase'],
                         attributes['Users.3.SNMPv3AuthenticationPassphrase'])
        self.assertEqual(expected['privacy_passphrase'],
                         attributes['Users.3.SNMPv3PrivacyPassphrase'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_login_password_complexity(self, mock_set):
        # The generated login password must satisfy iDRAC complexity: at least
        # one uppercase, lowercase, digit and allowed special character.
        self._snmpv3_conf(username='sl1-monitor')
        for _unused in range(20):
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=False) as task:
                self.management.configure_snmpv3_user(task)
            password = mock_set.call_args_list[0][0][1]['Users.3.Password']
            self.assertGreaterEqual(len(password), 20)
            self.assertTrue(any(c.isupper() for c in password), password)
            self.assertTrue(any(c.islower() for c in password), password)
            self.assertTrue(any(c.isdigit() for c in password), password)
            self.assertTrue(any(c in drac_mgmt._PASSWORD_SPECIAL
                                for c in password), password)
            mock_set.reset_mock()

    def test_configure_snmpv3_user_bad_auth_protocol(self):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.InvalidParameterValue,
                              self.management.configure_snmpv3_user,
                              task, auth_protocol='MD5SHA')

    def test_configure_snmpv3_user_bad_privacy_protocol(self):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.InvalidParameterValue,
                              self.management.configure_snmpv3_user,
                              task, privacy_protocol='RC4')

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_invalid_master(self, mock_set):
        self._snmpv3_conf()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for master in (None, '', 'short'):
                self.config(snmpv3_master_key=master, group='drac')
                self.assertRaises(exception.InvalidParameterValue,
                                  self.management.configure_snmpv3_user, task)
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_missing_identity(self, mock_set):
        self._snmpv3_conf(username='explicit', service_tag=None)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.NodeInventoryNotFound,
                              self.management.configure_snmpv3_user, task)
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_inspection_inventory(self, mock_set):
        self._snmpv3_conf(service_tag=None)
        self.config(data_backend='database', group='inventory')
        obj_utils.create_test_inventory(
            self.context, self.node,
            inventory_data={'system_vendor': {'serial_number': ' abc1234 '}},
            plugin_data={})
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.management.configure_snmpv3_user(task)
        expected = snmpv3.derive_credentials(
            'test-master-key-0123456789abcdefgh', 'ABC1234')
        self.assertEqual(expected['username'],
                         mock_set.call_args_list[0][0][1]['Users.3.UserName'])
        attributes = mock_set.call_args_list[1][0][1]
        self.assertEqual(expected['auth_passphrase'],
                         attributes['Users.3.SNMPv3AuthenticationPassphrase'])
        self.assertEqual(expected['privacy_passphrase'],
                         attributes['Users.3.SNMPv3PrivacyPassphrase'])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_invalid_inventory_identity(self, mock_set):
        self._snmpv3_conf(service_tag=None)
        self.config(data_backend='database', group='inventory')
        obj_utils.create_test_inventory(
            self.context, self.node,
            inventory_data={'system_vendor': {'serial_number': 'invalid-tag'}},
            plugin_data={})
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.InvalidParameterValue,
                              self.management.configure_snmpv3_user, task)
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_rejects_secret_step_args(self, mock_set):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(
                exception.InvalidParameterValue,
                self.management.configure_snmpv3_user, task,
                extra_attributes={'Users.3.Password': 'secret'})
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_privacy_requires_auth(self, mock_set):
        self._snmpv3_conf(username='sl1-monitor')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaises(exception.InvalidParameterValue,
                              self.management.configure_snmpv3_user,
                              task, auth_protocol='None')
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_derived_credentials(self, mock_set):
        master = 'test-master-key-0123456789abcdefgh'
        self._snmpv3_conf(master=master)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for tag in ('ABC1234', 'XYZ5678', 'ABC1234'):
                self.snmpv3_inventory.inventory_data = {
                    'system_vendor': {'serial_number': tag}}
                obj_utils.create_test_inventory(
                    self.context, self.node,
                    inventory_data=self.snmpv3_inventory.inventory_data,
                    plugin_data={})
                self.management.configure_snmpv3_user(task)
        payloads = [mock_set.call_args_list[i][0][1] for i in (1, 4, 7)]
        expected = snmpv3.derive_credentials(master, 'ABC1234')
        self.assertEqual(expected['auth_passphrase'],
                         payloads[0]['Users.3.SNMPv3AuthenticationPassphrase'])
        self.assertEqual(expected['privacy_passphrase'],
                         payloads[0]['Users.3.SNMPv3PrivacyPassphrase'])
        self.assertEqual(payloads[0], payloads[2])
        self.assertNotEqual(payloads[0], payloads[1])
        for call in mock_set.call_args_list:
            self.assertNotIn(master, str(call))

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_invalid_identity(self, mock_set):
        self._snmpv3_conf(username='explicit')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for tag in ('ABC123', 'AB-1234', 'ABſ1234'):
                self.snmpv3_inventory.inventory_data = {
                    'system_vendor': {'serial_number': tag}}
                obj_utils.create_test_inventory(
                    self.context, self.node,
                    inventory_data=self.snmpv3_inventory.inventory_data,
                    plugin_data={})
                self.assertRaises(exception.InvalidParameterValue,
                                  self.management.configure_snmpv3_user, task)
        mock_set.assert_not_called()

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_snmpv3_user_normalized_identity(self, mock_set):
        self._snmpv3_conf()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.snmpv3_inventory.inventory_data = {
                'system_vendor': {'serial_number': ' abc1234 '}}
            obj_utils.create_test_inventory(
                self.context, self.node,
                inventory_data=self.snmpv3_inventory.inventory_data,
                plugin_data={})
            self.management.configure_snmpv3_user(task)
        account = mock_set.call_args_list[0][0][1]
        attributes = mock_set.call_args_list[1][0][1]
        expected = snmpv3.derive_credentials(
            'test-master-key-0123456789abcdefgh', 'ABC1234')
        self.assertEqual(expected['username'], account['Users.3.UserName'])
        self.assertEqual(expected['auth_passphrase'],
                         attributes['Users.3.SNMPv3AuthenticationPassphrase'])
        self.assertEqual(expected['privacy_passphrase'],
                         attributes['Users.3.SNMPv3PrivacyPassphrase'])
