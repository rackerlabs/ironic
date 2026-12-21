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

import json
import os
import tempfile
from unittest import mock

import sushy
from sushy.oem.dell.resources.manager import job_collection
from sushy import taskmonitor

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
# setUp stubs the job queue read; its own test uses the real function.
_UNFINISHED_IMPORTS = drac_mgmt._unfinished_imports


_OIDC_CERTIFICATE = ('-----BEGIN CERTIFICATE-----\n'
                     'certificate-data\n'
                     '-----END CERTIFICATE-----')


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
        # An empty iDRAC job queue; the import guard has its own tests.
        unfinished = mock.patch.object(drac_mgmt, '_unfinished_imports',
                                       autospec=True, return_value=set())
        self.unfinished_imports = unfinished.start()
        self.addCleanup(unfinished.stop)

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
                          'deadline': 1600.0},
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
                          'deadline': 1600.0},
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
        filters = mock_manager.iter_nodes.call_args[1]['filters']
        self.assertEqual({states.CLEANFAIL, states.SERVICEFAIL},
                         filters['provision_state_in'])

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

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    def test_tenant_reset_submission(self, execute, set_attrs):
        manager = mock.Mock()
        monitor = manager.import_system_configuration.return_value
        monitor.task_monitor_uri = '/redfish/v1/TaskService/Tasks/1'
        execute.side_effect = lambda task, name, operation: operation(manager)
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            drac_mgmt._remove_tenant_accounts(
                task, [8, 9], {'Users.8.UserName': 't-aaaaaaaaaaaa',
                               'Users.9.UserName': ''})
            # Named accounts are disabled before the job queue check; blank
            # ones get a temporary name just before the import.
            self.assertEqual([
                mock.call(task, {'Users.8.Enable': 'Disabled'},
                          target='iDRAC'),
                mock.call(task, {'Users.9.Enable': 'Disabled',
                                 'Users.9.UserName': mock.ANY},
                          target='iDRAC')], set_attrs.call_args_list)
            self.assertTrue(tenant_user.is_tenant_username(
                set_attrs.call_args.args[1]['Users.9.UserName']))
        monitor.wait.assert_not_called()
        manager.import_system_configuration.assert_called_once_with(
            '<SystemConfiguration><Component FQDD="iDRAC.Embedded.1">'
            '<Attribute Name="Users.8#UserName"></Attribute>'
            '<Attribute Name="Users.8#Enable">Disabled</Attribute>'
            '<Attribute Name="Users.9#UserName"></Attribute>'
            '<Attribute Name="Users.9#Enable">Disabled</Attribute>'
            '</Component></SystemConfiguration>')
        self.node.refresh()
        self.assertEqual([8, 9], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertEqual(monitor.task_monitor_uri,
                         self.node.driver_internal_info[
                             drac_mgmt._TENANT_REMOVAL_TASK]['uri'])
        self.assertEqual(
            {'uri': monitor.task_monitor_uri, 'slots': [8, 9]},
            self.node.driver_internal_info[
                drac_mgmt._TENANT_REMOVAL_LAST_IMPORT])

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    def test_tenant_reset_submission_failure(self, execute, set_attrs):
        execute.side_effect = exception.RedfishError(error='Import failed')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(
                exception.RedfishError, 'Import failed',
                drac_mgmt._remove_tenant_accounts, task, [8],
                {'Users.8.UserName': ''})
        set_attrs.assert_called_once_with(
            mock.ANY, {'Users.8.Enable': 'Disabled',
                       'Users.8.UserName': mock.ANY}, target='iDRAC')
        self.node.refresh()
        self.assertEqual([8], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_tenant_reset_preparation_failure(self, set_attrs, execute):
        def fail_preparation(task, attributes, target):
            task.node.refresh()
            self.assertEqual([8, 9], task.node.driver_internal_info[
                drac_mgmt._TENANT_REMOVAL_PENDING])
            raise exception.RedfishError(error='Preparation failed')

        set_attrs.side_effect = fail_preparation
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(
                exception.RedfishError, 'Preparation failed',
                drac_mgmt._remove_tenant_accounts, task, [8, 9],
                {'Users.8.UserName': 't-aaaaaaaaaaaa', 'Users.9.UserName': ''})
        execute.assert_not_called()
        self.node.refresh()
        self.assertEqual([8, 9], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_blank_tenant_reset_retries_after_import_failure(
            self, set_attrs, get_attrs, execute):
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8])
        self.node.save()
        current = {'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
                   'Users.8.Privilege': 121, 'Users.8.SHA256Password': 'hash'}
        get_attrs.side_effect = lambda *a, **kw: current.copy()
        set_attrs.side_effect = lambda task, values, target: current.update(
            values)
        execute.side_effect = exception.RedfishError(error='Import failed')
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(exception.RedfishError, 'Import failed',
                                   self.management.remove_tenant_users, task)
        self.assertTrue(tenant_user.is_tenant_username(
            current['Users.8.UserName']))
        self.assertEqual('Disabled', current['Users.8.Enable'])
        self.node.refresh()
        self.assertEqual([8], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)
        # A retry recognizes the temporary tenant name without renaming it.
        execute.side_effect = None
        get_attrs.side_effect = [
            current.copy(), {'Users.8.UserName': '',
                             'Users.8.Enable': 'Disabled',
                             'Users.8.Privilege': 0,
                             'Users.8.SHA256Password': ''}]
        set_attrs.reset_mock()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self._run_remove_tenant_users(task)
            set_attrs.assert_called_once_with(
                task, {'Users.8.Enable': 'Disabled'}, target='iDRAC')
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_poll_and_restart(self, get_monitor, get_attrs):
        self.node.provision_state = states.CLEANWAIT
        self.node.clean_step = {'step': 'remove_tenant_users'}
        info = {'uri': '/redfish/v1/TaskService/Tasks/1',
                'slots': [8, 9], 'deadline': 200}
        self.node.set_driver_internal_info(drac_mgmt._TENANT_REMOVAL_TASK,
                                           info)
        self.node.set_driver_internal_info(drac_mgmt._TENANT_REMOVAL_PENDING,
                                           [8, 9])
        self.node.save()
        monitor = get_monitor.return_value
        monitor.is_processing = True
        with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                               return_value=100), \
                mock.patch.object(self.management, '_set_success',
                                  autospec=True) as success:
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=True) as task:
                self.management._check_tenant_removal(task)
            success.assert_not_called()
        get_attrs.assert_not_called()
        monitor.is_processing = False
        monitor.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_COMPLETED,
            task_status=sushy.HEALTH_OK)
        get_attrs.return_value = {
            'Users.%d.%s' % (slot, name): value
            for slot in (8, 9)
            for name, value in (('UserName', ''), ('Enable', 'Disabled'),
                                ('Privilege', '0'), ('IPMIKey', ''))}
        # A new interface and shared task recover the persisted monitor.
        management = drac_mgmt.DracRedfishManagement()
        with mock.patch.object(management, '_set_success',
                               autospec=True) as success:
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=True) as task:
                management._check_tenant_removal(task)
                success.assert_called_once_with(task)
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_does_not_resume_another_step(self, get_monitor):
        info = {'uri': '/redfish/v1/TaskService/Tasks/1',
                'slots': [8], 'deadline': 200}
        self.node.clean_step = {'step': 'other_step'}
        self.node.set_driver_internal_info(drac_mgmt._TENANT_REMOVAL_TASK,
                                           info)
        self.node.save()
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=True) as task:
            self.management._check_tenant_removal(task)
        get_monitor.assert_not_called()
        self.node.refresh()
        self.assertEqual(info, self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_TASK])

    def _setup_tenant_reset_wait(self, deadline=0):
        info = {'uri': '/redfish/v1/TaskService/Tasks/1',
                'slots': [8], 'deadline': deadline}
        self.node.provision_state = states.CLEANWAIT
        self.node.clean_step = {'step': 'remove_tenant_users'}
        self.node.set_driver_internal_info(drac_mgmt._TENANT_REMOVAL_TASK,
                                           info)
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_LAST_IMPORT,
            {'uri': info['uri'], 'slots': [8]})
        self.node.set_driver_internal_info(drac_mgmt._TENANT_REMOVAL_PENDING,
                                           [8])
        self.node.save()
        return info

    def _assert_tenant_retry_state(self):
        """A failed step keeps what a retry needs, but no task marker."""
        info = self.node.driver_internal_info
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK, info)
        self.assertEqual([8], info[drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertEqual('/redfish/v1/TaskService/Tasks/1',
                         info[drac_mgmt._TENANT_REMOVAL_LAST_IMPORT]['uri'])

    def _check_tenant_reset(self, shared=True):
        with mock.patch.object(self.management, '_set_failed',
                               autospec=True) as fail, \
                mock.patch.object(self.management, '_set_success',
                                  autospec=True) as success:
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=shared) as task:
                self.management._check_tenant_removal(task)
        self.node.refresh()
        return fail, success

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True,
                       side_effect=exception.RedfishError(error='No job'))
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_poll_failures(self, get_monitor, get_attrs,
                                        execute):
        # The Dell job cannot be read, so a polling error is unknown. Every
        # failure drops the task marker; a retry checks the job queue.
        for failure, message in (
                ('timeout', 'did not complete within'),
                ('connection', 'Unavailable'),
                ('http', 'Internal error'),
                ('task', 'Import is busy')):
            with self.subTest(failure=failure):
                self._setup_tenant_reset_wait()
                monitor = get_monitor.return_value
                monitor.is_processing = failure == 'timeout'
                monitor.get_task.return_value = mock.Mock(
                    task_state=sushy.TASK_STATE_EXCEPTION,
                    task_status=sushy.HEALTH_CRITICAL,
                    messages=[mock.Mock(message='Import is busy')])
                get_monitor.side_effect = {
                    'connection': exception.RedfishConnectionError(
                        node=self.node.uuid, error='Unavailable'),
                    'http': sushy.exceptions.SushyError('Internal error'),
                }.get(failure)
                fail, success = self._check_tenant_reset()
                fail.assert_called_once()
                self.assertIn(message, fail.call_args[0][2])
                success.assert_not_called()
                self._assert_tenant_retry_state()
        get_attrs.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    def test_tenant_reset_retry_follows_running_import(self, execute,
                                                       get_attrs):
        self._setup_tenant_reset_wait()
        # The failed attempt dropped its task marker.
        self.node.del_driver_internal_info(drac_mgmt._TENANT_REMOVAL_TASK)
        self.node.provision_state = states.CLEANING
        self.node.save()
        self.unfinished_imports.return_value = {'1'}
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.8.Privilege': 511}
        with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                               return_value=1000):
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=False) as task:
                self.assertEqual(states.CLEANWAIT,
                                 self.management.remove_tenant_users(task))
        # No second import was submitted.
        execute.assert_not_called()
        self.node.refresh()
        self.assertEqual(
            {'uri': '/redfish/v1/TaskService/Tasks/1', 'slots': [8],
             'deadline': 1000 + drac_mgmt.CONF.drac.tenant_reset_timeout},
            self.node.driver_internal_info[drac_mgmt._TENANT_REMOVAL_TASK])

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, '_get_connection', autospec=True)
    def test_tenant_reset_deleted_task_checks_job(self, get_connection,
                                                  get_attrs, execute):
        # The real get_task_monitor wraps the 404 in a RedfishError. A
        # missing task does not mean the import finished: the job decides.
        get_connection.side_effect = sushy.exceptions.ResourceNotFoundError(
            'GET', '/redfish/v1/TaskService/Tasks/1', mock.Mock())
        manager = mock.Mock()
        manager.job_collection._path = '/redfish/v1/Dell/Jobs'
        read_job = manager.job_collection._conn.get
        execute.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.8.Enable': 'Disabled',
                                  'Users.8.Privilege': 0}
        gone = sushy.exceptions.ResourceNotFoundError(
            'GET', '/redfish/v1/Dell/Jobs/1', mock.Mock())
        for name, job, outcome in (
                ('running', {'Id': '1', 'JobState': 'Running'}, 'wait'),
                ('completed', {'Id': '1', 'JobState': 'Completed'},
                 'success'),
                ('gone', gone, 'success'),
                ('failed', {'Id': '1', 'JobState': 'Failed'}, 'fail')):
            with self.subTest(job=name):
                info = self._setup_tenant_reset_wait(deadline=200)
                read_job.reset_mock()
                get_attrs.reset_mock()
                if isinstance(job, Exception):
                    read_job.side_effect = job
                else:
                    read_job.side_effect = None
                    read_job.return_value.json.return_value = job
                with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                                       return_value=100):
                    fail, success = self._check_tenant_reset()
                read_job.assert_called_once_with('/redfish/v1/Dell/Jobs/1')
                if outcome == 'wait':
                    fail.assert_not_called()
                    success.assert_not_called()
                    get_attrs.assert_not_called()
                    self.assertEqual(info, self.node.driver_internal_info[
                        drac_mgmt._TENANT_REMOVAL_TASK])
                elif outcome == 'success':
                    success.assert_called_once()
                    fail.assert_not_called()
                    for key in (drac_mgmt._TENANT_REMOVAL_TASK,
                                drac_mgmt._TENANT_REMOVAL_PENDING,
                                drac_mgmt._TENANT_REMOVAL_LAST_IMPORT):
                        self.assertNotIn(key, self.node.driver_internal_info)
                else:
                    fail.assert_called_once()
                    success.assert_not_called()
                    get_attrs.assert_not_called()
                    self._assert_tenant_retry_state()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_malformed_monitor_checks_job(
            self, get_monitor, execute, get_attrs):
        conn = mock.Mock()
        response = conn.get.return_value
        response.status_code = 202
        get_monitor.side_effect = (
            lambda node, uri: taskmonitor.TaskMonitor(conn, uri))
        execute.return_value = {'JobState': 'Running'}
        for body in (b'invalid JSON', b'null', b'[]'):
            response.content = body
            response.json.side_effect = lambda: json.loads(response.content)
            for deadline in (200, 0):
                with self.subTest(body=body, deadline=deadline):
                    info = self._setup_tenant_reset_wait(deadline=deadline)
                    execute.reset_mock()
                    with mock.patch.object(drac_mgmt.time, 'time',
                                           autospec=True, return_value=100):
                        fail, success = self._check_tenant_reset()
                    execute.assert_called_once_with(
                        mock.ANY, 'read tenant account reset job', mock.ANY)
                    success.assert_not_called()
                    get_attrs.assert_not_called()
                    if deadline == 0:
                        fail.assert_called_once()
                        self._assert_tenant_retry_state()
                    else:
                        fail.assert_not_called()
                        self.assertEqual(info, self.node.driver_internal_info[
                            drac_mgmt._TENANT_REMOVAL_TASK])

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_malformed_job_keeps_import(
            self, get_monitor, execute, get_attrs):
        get_monitor.side_effect = exception.RedfishError(error='No monitor')
        for payload in (None, []):
            for deadline in (200, 0):
                with self.subTest(payload=payload, deadline=deadline):
                    info = self._setup_tenant_reset_wait(deadline=deadline)
                    execute.return_value = payload
                    with mock.patch.object(drac_mgmt.time, 'time',
                                           autospec=True, return_value=100):
                        fail, success = self._check_tenant_reset()
                    success.assert_not_called()
                    get_attrs.assert_not_called()
                    if deadline == 0:
                        fail.assert_called_once()
                        self._assert_tenant_retry_state()
                    else:
                        fail.assert_not_called()
                        self.assertEqual(info, self.node.driver_internal_info[
                            drac_mgmt._TENANT_REMOVAL_TASK])

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, '_get_connection', autospec=True)
    def test_tenant_reset_other_redfish_error_keeps_import(self,
                                                           get_connection,
                                                           get_attrs):
        # _get_connection raises a plain RedfishError for authentication
        # and client errors; the import may still be running, so it is
        # followed until the deadline.
        get_connection.side_effect = exception.RedfishError(
            error='Access denied')
        for deadline, failed in ((200, False), (0, True)):
            with self.subTest(deadline=deadline):
                info = self._setup_tenant_reset_wait(deadline=deadline)
                with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                                       return_value=100):
                    fail, success = self._check_tenant_reset()
                self.assertEqual(failed, fail.called)
                success.assert_not_called()
                get_attrs.assert_not_called()
                if failed:
                    self._assert_tenant_retry_state()
                else:
                    self.assertEqual(info, self.node.driver_internal_info[
                        drac_mgmt._TENANT_REMOVAL_TASK])

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_keeps_pending_slots_the_import_did_not_cover(
            self, get_monitor, get_attrs):
        # The step followed an earlier import of slot 8. Slot 9 is blank
        # with leftover grants and was never in that import.
        self._setup_tenant_reset_wait()
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8, 9])
        self.node.save()
        get_monitor.return_value.is_processing = False
        get_monitor.return_value.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_COMPLETED,
            task_status=sushy.HEALTH_OK)
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.8.Enable': 'Disabled',
                                  'Users.8.Privilege': 0}
        fail, success = self._check_tenant_reset()
        success.assert_called_once()
        fail.assert_not_called()
        self.node.refresh()
        self.assertEqual([9], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_remove_tenant_users_rescans_after_followed_import(
            self, get_monitor, get_attrs, execute, set_attrs):
        # An interrupted configure_tenant_user left an import for another
        # project's slot 8; this project's account in slot 6 was not in it.
        self._setup_tenant_reset_wait()
        self.node.del_driver_internal_info(drac_mgmt._TENANT_REMOVAL_TASK)
        self.node.provision_state = states.CLEANING
        self.node.save()
        self.unfinished_imports.return_value = {'1'}
        get_attrs.return_value = {'Users.8.UserName': ''}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertEqual(states.CLEANWAIT,
                             self.management.remove_tenant_users(task))
            self.assertFalse(
                task.node.driver_internal_info['skip_current_clean_step'])
        execute.assert_not_called()
        set_attrs.assert_not_called()
        self.node.provision_state = states.CLEANWAIT
        self.node.save()
        get_monitor.return_value.is_processing = False
        get_monitor.return_value.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_COMPLETED,
            task_status=sushy.HEALTH_OK)
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.8.Enable': 'Disabled',
                                  'Users.8.Privilege': 0}
        fail, success = self._check_tenant_reset()
        success.assert_called_once()
        # The conductor runs the step again, which finds slot 6.
        self.unfinished_imports.return_value = set()
        self.node.provision_state = states.CLEANING
        self.node.save()
        get_attrs.return_value = {'Users.6.UserName': 't-aaaaaaaaaaaa',
                                  'Users.6.Enable': 'Enabled',
                                  'Users.6.Privilege': 1,
                                  'Users.8.UserName': ''}
        manager = mock.Mock()
        manager.import_system_configuration.return_value = mock.Mock(
            task_monitor_uri='/redfish/v1/TaskService/Tasks/2')
        execute.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertEqual(states.CLEANWAIT,
                             self.management.remove_tenant_users(task))
        profile = manager.import_system_configuration.call_args[0][0]
        self.assertIn('Users.6#UserName', profile)
        self.assertNotIn('Users.8#UserName', profile)
        self.node.refresh()
        self.assertEqual([6], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        self.assertEqual(
            {'uri': '/redfish/v1/TaskService/Tasks/2', 'slots': [6]},
            self.node.driver_internal_info[
                drac_mgmt._TENANT_REMOVAL_LAST_IMPORT])

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_keeps_following_running_import(self, get_monitor,
                                                         execute, get_attrs):
        get_monitor.return_value.is_processing = True
        self.unfinished_imports.return_value = {'1'}
        get_attrs.return_value = {'Users.8.UserName': ''}
        self._setup_tenant_reset_wait()
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                fail, success = self._check_tenant_reset()
                fail.assert_called_once()
                self.assertIn('did not complete within', fail.call_args[0][2])
                success.assert_not_called()
                self._assert_tenant_retry_state()
                # The retry finds the import in the job queue and follows it.
                self.node.provision_state = states.CLEANING
                self.node.save()
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.assertEqual(
                        states.CLEANWAIT,
                        self.management.remove_tenant_users(task))
                self.node.refresh()
                self.node.provision_state = states.CLEANWAIT
                # Let the refreshed wait time out again.
                self.node.set_driver_internal_info(
                    drac_mgmt._TENANT_REMOVAL_TASK, dict(
                        self.node.driver_internal_info[
                            drac_mgmt._TENANT_REMOVAL_TASK], deadline=0))
                self.node.save()
        # No second import was submitted.
        execute.assert_not_called()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_keeps_following_running_dell_job(
            self, get_monitor, execute, get_attrs):
        get_monitor.side_effect = self._bad_request()
        manager = mock.Mock()
        manager.job_collection._path = '/redfish/v1/Dell/Jobs'
        manager.job_collection._conn.get.return_value.json.return_value = {
            'Id': '1', 'JobState': 'Running'}
        execute.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        self.unfinished_imports.return_value = {'1'}
        get_attrs.return_value = {'Users.8.UserName': ''}
        self._setup_tenant_reset_wait()
        for attempt in range(3):
            with self.subTest(attempt=attempt):
                fail, success = self._check_tenant_reset()
                fail.assert_called_once()
                success.assert_not_called()
                self._assert_tenant_retry_state()
                self.node.provision_state = states.CLEANING
                self.node.save()
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.assertEqual(
                        states.CLEANWAIT,
                        self.management.remove_tenant_users(task))
                self.node.refresh()
                self.node.provision_state = states.CLEANWAIT
                self.node.set_driver_internal_info(
                    drac_mgmt._TENANT_REMOVAL_TASK, dict(
                        self.node.driver_internal_info[
                            drac_mgmt._TENANT_REMOVAL_TASK], deadline=0))
                self.node.save()
        manager.import_system_configuration.assert_not_called()
        manager.job_collection._conn.get.assert_called_with(
            '/redfish/v1/Dell/Jobs/1')

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    def test_unfinished_imports(self, execute):
        manager = mock.Mock()
        manager.job_collection._path = '/redfish/v1/Dell/Jobs/'
        read_jobs = manager.job_collection._conn.get
        read_jobs.return_value.json.return_value = {'Members': [
            {'Id': 'JID_%s' % state, 'JobType': 'ImportConfiguration',
             'JobState': state}
            for state in ('New', 'Scheduled', 'Running', 'Paused',
                          'Completed', 'Failed')] + [
            {'Id': 'JID_reboot', 'JobType': 'RebootForce',
             'JobState': 'Running'}]}
        execute.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=True) as task:
            self.assertEqual(
                {'JID_New', 'JID_Scheduled', 'JID_Running', 'JID_Paused'},
                _UNFINISHED_IMPORTS(task))
            read_jobs.assert_called_once_with(
                '/redfish/v1/Dell/Jobs?$expand=.($levels=1)')
            # An unreadable queue may hide a running import.
            read_jobs.return_value.json.return_value = {}
            self.assertRaisesRegex(exception.RedfishError,
                                   'Unable to check node',
                                   _UNFINISHED_IMPORTS, task)
            execute.side_effect = exception.RedfishError(error='Unavailable')
            self.assertRaisesRegex(exception.RedfishError,
                                   'Unable to check node.*Unavailable',
                                   _UNFINISHED_IMPORTS, task)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_tenant_reset_refuses_running_import(self, set_attrs, get_attrs,
                                                 execute):
        # An import this node did not record is running: one started
        # outside Ironic, or ours if the conductor stopped before saving it.
        get_attrs.return_value = {'Users.8.UserName': 't-aaaaaaaaaaaa',
                                  'Users.8.Privilege': 1}
        self.unfinished_imports.return_value = {'JID_9'}
        for last in (None, {'uri': '/redfish/v1/TaskService/Tasks/JID_1',
                            'slots': [8]}):
            with self.subTest(last=last):
                if last:
                    self.node.set_driver_internal_info(
                        drac_mgmt._TENANT_REMOVAL_LAST_IMPORT, last)
                    self.node.save()
                with task_manager.acquire(self.context, self.node.uuid,
                                          shared=False) as task:
                    self.assertRaisesRegex(
                        exception.RedfishError,
                        'JID_9 is running.*clear_job_queue',
                        self.management.remove_tenant_users, task)
                # Access is revoked even though the import is refused.
                set_attrs.assert_called_once_with(
                    mock.ANY, {'Users.8.Enable': 'Disabled'},
                    target='iDRAC')
                set_attrs.reset_mock()
                execute.assert_not_called()
                self.node.refresh()
                self.assertEqual([8], self.node.driver_internal_info[
                    drac_mgmt._TENANT_REMOVAL_PENDING])
                self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                                 self.node.driver_internal_info)

    @mock.patch.object(drac_mgmt.LOG, 'exception', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_unexpected_error_fails_step(self, get_monitor,
                                                      get_attrs, log_exc):
        # For example a task body that does not parse.
        monitor = get_monitor.return_value
        monitor.is_processing = False
        monitor.get_task.side_effect = ValueError('Bad task body')
        self._setup_tenant_reset_wait(deadline=200)
        with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                               return_value=100):
            fail, success = self._check_tenant_reset()
        fail.assert_called_once()
        self.assertIn('Bad task body', fail.call_args[0][2])
        success.assert_not_called()
        log_exc.assert_called_once()
        get_attrs.assert_not_called()
        self._assert_tenant_retry_state()

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_discards_stale_task(self, set_attrs,
                                                     get_attrs):
        # A callback timeout left the marker, and the slot was reset since.
        self._setup_tenant_reset_wait()
        self.node.del_driver_internal_info(drac_mgmt._TENANT_REMOVAL_PENDING)
        self.node.provision_state = states.CLEANING
        self.node.save()
        get_attrs.return_value = {'Users.8.UserName': ''}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertIsNone(self.management.remove_tenant_users(task))
        set_attrs.assert_not_called()
        self.unfinished_imports.assert_not_called()
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True,
                       side_effect=sushy.exceptions.SushyError(
                           'Internal error'))
    def test_tenant_reset_deleted_job_uses_readback(self, get_monitor,
                                                    get_attrs, execute):
        # For example clear_job_queue deleted the job: nothing is running.
        manager = mock.Mock()
        manager.job_collection._path = '/redfish/v1/Dell/Jobs'
        manager.job_collection._conn.get.side_effect = (
            sushy.exceptions.ResourceNotFoundError(
                'GET', '/redfish/v1/Dell/Jobs/1', mock.Mock()))
        execute.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.8.Enable': 'Disabled',
                                  'Users.8.Privilege': 0}
        self._setup_tenant_reset_wait(deadline=200)
        with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                               return_value=100):
            fail, success = self._check_tenant_reset()
        fail.assert_not_called()
        success.assert_called_once()
        manager.job_collection._conn.get.assert_called_once_with(
            '/redfish/v1/Dell/Jobs/1')
        for key in (drac_mgmt._TENANT_REMOVAL_TASK,
                    drac_mgmt._TENANT_REMOVAL_PENDING,
                    drac_mgmt._TENANT_REMOVAL_LAST_IMPORT):
            self.assertNotIn(key, self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_rechecks_state_after_lock(self, get_monitor,
                                                    get_attrs):
        monitor = get_monitor.return_value
        monitor.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_COMPLETED,
            task_status=sushy.HEALTH_OK)
        newer = {'uri': '/redfish/v1/TaskService/Tasks/2', 'slots': [8],
                 'deadline': 0}
        changes = {
            'newer_import': lambda node: node.set_driver_internal_info(
                drac_mgmt._TENANT_REMOVAL_TASK, newer),
            'other_step': lambda node: setattr(
                node, 'clean_step', {'step': 'other_step'}),
            'not_waiting': lambda node: setattr(
                node, 'provision_state', states.CLEANFAIL),
        }
        # Success path (finished import) and failure path (timeout).
        real_upgrade = task_manager.TaskManager.upgrade_lock
        for processing in (False, True):
            for name, change in changes.items():
                with self.subTest(processing=processing, change=name):
                    self._setup_tenant_reset_wait()
                    monitor.is_processing = processing
                    def upgrade(task, *args, change=change, **kwargs):
                        # Another operation changes the node meanwhile.
                        node = objects.Node.get_by_uuid(self.context,
                                                        self.node.uuid)
                        change(node)
                        node.save()
                        real_upgrade(task, *args, **kwargs)

                    with mock.patch.object(task_manager.TaskManager,
                                           'upgrade_lock', autospec=True,
                                           side_effect=upgrade):
                        fail, success = self._check_tenant_reset()
                    fail.assert_not_called()
                    success.assert_not_called()
                    get_attrs.assert_not_called()
                    self.assertEqual([8], self.node.driver_internal_info[
                        drac_mgmt._TENANT_REMOVAL_PENDING])
                    self.assertIn(drac_mgmt._TENANT_REMOVAL_TASK,
                                  self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True,
                       side_effect=exception.RedfishError(error='No job'))
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_poll_error_retried_before_deadline(self,
                                                             get_monitor,
                                                             execute):
        info = {'uri': '/redfish/v1/TaskService/Tasks/1',
                'slots': [8], 'deadline': 200}
        self.node.clean_step = {'step': 'remove_tenant_users'}
        self.node.set_driver_internal_info(drac_mgmt._TENANT_REMOVAL_TASK,
                                           info)
        self.node.save()
        get_monitor.side_effect = exception.RedfishConnectionError(
            node=self.node.uuid, error='Unavailable')
        with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                               return_value=100), \
                mock.patch.object(self.management, '_set_failed',
                                  autospec=True) as fail:
            with task_manager.acquire(self.context, self.node.uuid,
                                      shared=True) as task:
                self.management._check_tenant_removal(task)
                self.assertTrue(task.shared)
        fail.assert_not_called()
        self.node.refresh()
        self.assertEqual(info, self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_TASK])

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    def test_tenant_reset_wait_states(self, execute, get_attrs):
        self._tenant_credentials()
        # Slot 6 is pending, and its import is still running.
        self.unfinished_imports.return_value = {'1'}
        get_attrs.return_value = {'Users.6.UserName': '',
                                  'Users.6.Privilege': 511}
        for step_type, state in (('clean', states.CLEANWAIT),
                                 ('deploy', states.DEPLOYWAIT),
                                 ('service', states.SERVICEWAIT)):
            with self.subTest(step_type=step_type):
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    for name in ('clean', 'deploy', 'service'):
                        setattr(task.node, name + '_step', {})
                    setattr(task.node, step_type + '_step',
                            {'step': 'configure_tenant_user'})
                    task.node.set_driver_internal_info(
                        drac_mgmt._TENANT_REMOVAL_PENDING, [6])
                    task.node.set_driver_internal_info(
                        drac_mgmt._TENANT_REMOVAL_LAST_IMPORT,
                        {'uri': '/redfish/v1/TaskService/Tasks/1',
                         'slots': [6]})
                    task.node.save()
                    self.assertEqual(
                        state, self.management.configure_tenant_user(
                            task, 'Tenant', ['Login'], []))
                    self.assertTrue(task.node.driver_internal_info[
                        {'clean': 'cleaning_polling',
                         'deploy': 'deployment_polling',
                         'service': 'servicing_polling'}[step_type]])
                    self.assertFalse(task.node.driver_internal_info[
                        'skip_current_%s_step' % step_type])
        execute.assert_not_called()

    @mock.patch.object(drac_mgmt.secrets, 'token_hex', autospec=True,
                       return_value='bbbbbbbbbbbb')
    @mock.patch.object(drac_mgmt, '_configure_tenant_role', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_tenant_user_reuses_reset_slot(
            self, set_attrs, get_attrs, execute, configure_role, token_hex):
        # iDRAC9 SCP reset; iDRAC10 deletion is covered separately.
        self._tenant_credentials()
        for field, reset_value, value in (('Privilege', 0, 1),):
            for username in ('', self.tenant_username):
                with self.subTest(field=field, username=username):
                    self.node.refresh()
                    self.node.set_driver_internal_info(
                        drac_mgmt._TENANT_REMOVAL_PENDING, [6])
                    self.node.save()
                    set_attrs.reset_mock()
                    configure_role.reset_mock()
                    token_hex.reset_mock()
                    current = {'Users.6.UserName': username,
                               'Users.6.' + field: value,
                               'Users.6.Enable': 'Disabled',
                               'Users.6.IPMIKey': 'leftover',
                               'Users.6.SHA256Password': 'leftover',
                               'Users.6.SHA256PasswordSalt': 'leftover'}
                    reset = {key: '' for key in current}
                    reset.update({'Users.6.Enable': 'Disabled',
                                  'Users.6.' + field: reset_value})
                    attributes = drac_mgmt._tenant_base_attributes('Users.6.')
                    attributes['Users.6.' + field] = value

                    def apply(actual_task, values, target):
                        # Firmware may reject disabling an unnamed slot.
                        if (not current['Users.6.UserName']
                                and 'Users.6.Enable' in values
                                and not values.get('Users.6.UserName')):
                            raise exception.RedfishError(error='Blank user')
                        current.update(values)

                    def import_profile(profile):
                        # iDRAC9 treats clearing an already-blank name as a
                        # no-op, retaining grants and credential hashes.
                        if current['Users.6.UserName']:
                            current.update(reset)
                        return mock.Mock()

                    manager = mock.Mock()
                    manager.import_system_configuration.side_effect = (
                        import_profile)
                    set_attrs.side_effect = apply
                    get_attrs.side_effect = lambda *a, **kw: current.copy()
                    execute.side_effect = (
                        lambda actual_task, name, operation:
                        operation(manager))
                    with task_manager.acquire(
                            self.context, self.node.uuid,
                            shared=False) as task:
                        self._run_configure_tenant_user(
                            task, role_name='Tenant', privileges=['Login'],
                            oem_privileges=[])
                        preparation = {'Users.6.Enable': 'Disabled'}
                        if not username:
                            preparation['Users.6.UserName'] = 't-bbbbbbbbbbbb'
                            token_hex.assert_called_once_with(6)
                        else:
                            token_hex.assert_not_called()
                        self.assertEqual([
                            mock.call(task, preparation, target='iDRAC'),
                            mock.call(task, {
                                'Users.6.UserName': self.tenant_username,
                                'Users.6.Password': self.tenant_password},
                                target='iDRAC'),
                            mock.call(task, attributes, target='iDRAC')],
                            set_attrs.call_args_list)
                        manager.import_system_configuration.assert_called_once()
                        self.assertEqual('', current['Users.6.IPMIKey'])
                        self.assertEqual('', current['Users.6.SHA256Password'])
                        self.assertEqual('',
                                         current['Users.6.SHA256PasswordSalt'])
                        configure_role.assert_not_called()
                        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                                         task.node.driver_internal_info)
                        self.assertNotIn(self.tenant_password,
                                         json.dumps(
                                             task.node.driver_internal_info))

    def _run_tenant_step(self, task, step_name, **kwargs):
        """Drive a submitted import and the conductor's configuration retry."""
        task.node.clean_step = {'step': step_name, 'args': kwargs}
        task.node.save()
        execute = drac_utils.execute_oem_manager_method
        previous_effect = execute.side_effect
        monitor = mock.Mock(task_monitor_uri='/redfish/v1/TaskService/Tasks/1',
                            is_processing=False)
        monitor.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_COMPLETED,
            task_status=sushy.HEALTH_OK)

        def submit(*args):
            if previous_effect:
                result = previous_effect(*args)
                result.task_monitor_uri = monitor.task_monitor_uri
            return monitor

        with mock.patch.object(execute, 'side_effect', submit), \
                mock.patch.object(redfish_utils, 'get_task_monitor',
                                  autospec=True, return_value=monitor), \
                mock.patch.object(self.management, '_set_success',
                                  autospec=True), \
                mock.patch.object(self.management, '_set_failed',
                                  autospec=True) as failed:
            method = getattr(self.management, step_name)
            result = method(task, **kwargs)
            if result is not None:
                self.assertEqual(states.CLEANWAIT, result)
                # Both steps run again after the reset to rescan slots.
                self.assertFalse(
                    task.node.driver_internal_info['skip_current_clean_step'])
                # The conductor moves the node to the wait state.
                task.node.provision_state = states.CLEANWAIT
                task.node.save()
                self.management._check_tenant_removal(task)
                if failed.called:
                    raise exception.RedfishError(error=failed.call_args[0][2])
                if step_name == 'configure_tenant_user':
                    self.assertIsNone(method(task, **kwargs))
        return result

    def _run_remove_tenant_users(self, task):
        return self._run_tenant_step(task, 'remove_tenant_users')

    def _run_configure_tenant_user(self, task, **kwargs):
        return self._run_tenant_step(task, 'configure_tenant_user', **kwargs)



    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_system', autospec=True)
    def test_configure_tenant_user_replaces_other_project(
            self, get_system, set_attrs, get_attrs, execute_oem):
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
        get_attrs.side_effect = [
            current,
            {**current, 'Users.7.UserName': '',
             'Users.7.Enable': 'Disabled', 'Users.7.Privilege': 0},
            {**current, 'Users.7.UserName': '', 'Users.7.Privilege': 0},
            {**current, 'Users.7.UserName': self.tenant_username,
             **attributes},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self._run_configure_tenant_user(
                task, role_name='Tenant', privileges=['Login'],
                oem_privileges=[])
            self.assertEqual([
                mock.call(task, {'Users.7.Enable': 'Disabled'},
                          target='iDRAC'),
                mock.call(task, {
                    'Users.7.UserName': self.tenant_username,
                    'Users.7.Password': self.tenant_password,
                }, target='iDRAC'),
                mock.call(task, attributes, target='iDRAC'),
            ], set_attrs.call_args_list)
        get_system.assert_not_called()

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_configure_tenant_user_removes_duplicates(
            self, set_attrs, get_attrs, execute_oem):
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
        get_attrs.side_effect = [
            current,
            {**current, 'Users.9.UserName': '',
             'Users.9.Enable': 'Disabled', 'Users.9.Privilege': 0},
            {**current, 'Users.9.UserName': ''},
            {**current, **attributes, 'Users.9.UserName': ''},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self._run_configure_tenant_user(
                task, role_name='Tenant', privileges=['Login'],
                oem_privileges=[])
            self.assertEqual([
                mock.call(task, {'Users.9.Enable': 'Disabled'},
                          target='iDRAC'),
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

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users(self, set_attrs, get_attrs, execute_oem):
        current = {'Users.2.UserName': 'root',
                   'Users.5.UserName': 'uc-abc1234',
                   'Users.6.UserName': 'ops',
                   'Users.8.UserName': 't-aaaaaaaaaaaa',
                   'Users.9.UserName': 't-bbbbbbbbbbbb'}
        get_attrs.side_effect = [
            current,
            {**current, 'Users.8.UserName': '', 'Users.9.UserName': '',
             'Users.8.Enable': 'Disabled', 'Users.9.Enable': 'Disabled',
             'Users.8.Privilege': 0, 'Users.9.Privilege': 0,
             'Users.8.IPMIKey': '', 'Users.9.SHA1v3Key': ''},
        ]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self._run_remove_tenant_users(task)
            set_attrs.assert_called_once_with(
                task, {'Users.8.Enable': 'Disabled',
                       'Users.9.Enable': 'Disabled'}, target='iDRAC')
            self.assertEqual(1, execute_oem.call_count)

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

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_readback_failure(
            self, set_attrs, get_attrs, execute_oem):
        current = {'Users.8.UserName': 't-aaaaaaaaaaaa'}
        get_attrs.side_effect = [current, current]
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertRaisesRegex(exception.RedfishError,
                                   'Tenant accounts remain',
                                   self._run_remove_tenant_users, task)

    def test_check_reset_task_without_messages(self):
        monitor = mock.Mock()
        monitor.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_EXCEPTION,
            task_status=sushy.HEALTH_CRITICAL, messages=None)
        self.assertRaisesRegex(
            exception.RedfishError, 'did not complete.*state .*status',
            drac_mgmt._check_reset_task, monitor)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_leftover_role(
            self, set_attrs, get_attrs, execute_oem):
        removed = {'Users.8.UserName': '', 'Users.8.Enable': 'Disabled'}
        for role, remains in (('None', False), ('Tenant', True)):
            with self.subTest(role=role):
                get_attrs.side_effect = [
                    {'Users.8.UserName': 't-aaaaaaaaaaaa'},
                    {**removed, 'Users.8.Role': role},
                ]
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    if remains:
                        self.assertRaisesRegex(
                            exception.RedfishError,
                            'Tenant accounts remain',
                            self._run_remove_tenant_users, task)
                    else:
                        self._run_remove_tenant_users(task)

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
        for key in (drac_mgmt._TENANT_REMOVAL_PENDING,
                    drac_mgmt._TENANT_REMOVAL_TASK):
            self.assertNotIn(key, self.node.driver_internal_info)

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
                self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                                 self.node.driver_internal_info)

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

    @staticmethod
    def _bad_request():
        """The HTTP 400 iDRAC returns for a failed import task."""
        return sushy.exceptions.BadRequestError(
            'GET', '/redfish/v1/TaskService/Tasks/1',
            mock.Mock(status_code=400,
                      json=mock.Mock(side_effect=ValueError)))

    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_failed_job_is_terminal(
            self, get_monitor, get_attrs, execute, set_attrs):
        get_monitor.side_effect = self._bad_request()
        manager = mock.Mock()
        conn = mock.Mock()
        conn.get.return_value.json.return_value = {}
        jobs_uri = '/redfish/v1/Managers/iDRAC.Embedded.1/Jobs'
        manager.job_collection = job_collection.DellJobCollection(
            conn, jobs_uri)
        conn.get.reset_mock()
        conn.get.return_value.json.return_value = {
            'Id': '1', 'JobState': 'Failed', 'MessageId': 'SYS067',
            'Message': 'Import failed'}
        manager.import_system_configuration.return_value = mock.Mock(
            task_monitor_uri='/redfish/v1/TaskService/Tasks/2')
        execute.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        self._setup_tenant_reset_wait(deadline=200)
        with mock.patch.object(drac_mgmt.time, 'time', autospec=True,
                               return_value=100):
            fail, success = self._check_tenant_reset()
        # Fails at once, well before the deadline.
        fail.assert_called_once()
        self.assertIn('SYS067', fail.call_args[0][2])
        success.assert_not_called()
        get_attrs.assert_not_called()
        conn.get.assert_called_once_with(jobs_uri + '/1')
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                         self.node.driver_internal_info)
        self.assertEqual([8], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])
        # A retry submits a fresh import for the pending slot only.
        self.node.provision_state = states.CLEANING
        self.node.save()
        get_attrs.side_effect = None
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.9.UserName': 'ops'}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            self.assertEqual(states.CLEANWAIT,
                             self.management.remove_tenant_users(task))
        manager.import_system_configuration.assert_called_once()
        self.assertEqual(['Users.8.Enable', 'Users.8.UserName'],
                         sorted(set_attrs.call_args[0][1]))
        self.node.refresh()
        self.assertEqual(
            '/redfish/v1/TaskService/Tasks/2',
            self.node.driver_internal_info[
                drac_mgmt._TENANT_REMOVAL_TASK]['uri'])

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(redfish_utils, 'get_task_monitor', autospec=True)
    def test_tenant_reset_job_outcome_on_http_400(
            self, get_monitor, get_attrs, execute):
        get_monitor.side_effect = self._bad_request()
        get_attrs.return_value = {'Users.8.UserName': '',
                                  'Users.8.Enable': 'Disabled',
                                  'Users.8.Privilege': 0}
        for state in ('Running', 'UserIntervention', 'Unknown', None,
                      'Completed', 'CompletedWithErrors', 'Failed',
                      'RebootFailed'):
            with self.subTest(state=state):
                info = self._setup_tenant_reset_wait(deadline=200)
                execute.return_value = {'Id': '1', 'JobState': state}
                with mock.patch.object(drac_mgmt.time, 'time',
                                       autospec=True, return_value=100):
                    fail, success = self._check_tenant_reset()
                if state == 'Completed':
                    fail.assert_not_called()
                    # A completed job leaves the result to the readback.
                    success.assert_called_once()
                    self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                                     self.node.driver_internal_info)
                    self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                                     self.node.driver_internal_info)
                elif state in ('CompletedWithErrors', 'Failed',
                               'RebootFailed'):
                    fail.assert_called_once()
                    success.assert_not_called()
                    self.assertNotIn(drac_mgmt._TENANT_REMOVAL_TASK,
                                     self.node.driver_internal_info)
                    self.assertEqual([8], self.node.driver_internal_info[
                        drac_mgmt._TENANT_REMOVAL_PENDING])
                else:
                    # A running job is still followed.
                    fail.assert_not_called()
                    success.assert_not_called()
                    self.assertEqual(info, self.node.driver_internal_info[
                        drac_mgmt._TENANT_REMOVAL_TASK])

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_string_privilege(
            self, set_attrs, get_attrs, execute_oem):
        for privilege in ('0', '0x0'):
            with self.subTest(privilege=privilege):
                get_attrs.side_effect = [
                    {'Users.8.UserName': 't-aaaaaaaaaaaa'},
                    {'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
                     'Users.8.Privilege': privilege},
                ]
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    self._run_remove_tenant_users(task)
                self.node.refresh()
                self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                                 self.node.driver_internal_info)
        self.assertEqual(2, execute_oem.call_count)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_incomplete_reset(
            self, set_attrs, get_attrs, execute_oem):
        removed = {'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
                   'Users.8.Privilege': 0, 'Users.8.IPMIKey': '',
                   'Users.8.MD5v3Key': '', 'Users.8.SHA1v3Key': '',
                   'Users.8.SHA384v3Key': '', 'Users.8.SHA512v3Key': ''}
        with task_manager.acquire(self.context, self.node.uuid,
                                  shared=False) as task:
            for key in removed:
                with self.subTest(attribute=key):
                    get_attrs.side_effect = [
                        {'Users.8.UserName': 't-aaaaaaaaaaaa'},
                        {**removed, key: 1 if key.endswith('Privilege')
                         else 'leftover'},
                    ]
                    self.assertRaisesRegex(
                        exception.RedfishError, 'Tenant accounts remain',
                        self._run_remove_tenant_users, task)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_retries_partial_reset(
            self, set_attrs, get_attrs, execute_oem):
        original = {'Users.8.UserName': 't-aaaaaaaaaaaa'}
        removed = {'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
                   'Users.8.Privilege': 0, 'Users.8.IPMIKey': ''}
        for leftover in ({'Users.8.Privilege': 511},
                         {'Users.8.IPMIKey': 'leftover'}):
            with self.subTest(leftover=leftover):
                partial = {**removed, **leftover}
                # Two incomplete imports must both fail, even though the
                # second invocation sees an empty username. Reacquire the
                # node each time to exercise persisted retry state.
                for current in (original, partial):
                    get_attrs.side_effect = [current, partial]
                    with task_manager.acquire(
                            self.context, self.node.uuid,
                            shared=False) as task:
                        self.assertRaisesRegex(
                            exception.RedfishError,
                            'Tenant accounts remain',
                            self._run_remove_tenant_users, task)
                    self.node.refresh()
                    self.assertEqual([8], self.node.driver_internal_info[
                        drac_mgmt._TENANT_REMOVAL_PENDING])
                get_attrs.side_effect = [partial, removed]
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    self._run_remove_tenant_users(task)
                self.node.refresh()
                self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                                 self.node.driver_internal_info)
        self.assertEqual(6, execute_oem.call_count)

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_skips_already_reset_slots(
            self, set_attrs, get_attrs, execute_oem):
        # An earlier import finished but its step timed out or failed.
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8])
        self.node.save()
        get_attrs.return_value = {
            'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
            'Users.8.Privilege': 0, 'Users.8.SHA256Password': ''}
        with task_manager.acquire(
                self.context, self.node.uuid, shared=False) as task:
            self._run_remove_tenant_users(task)
        set_attrs.assert_not_called()
        execute_oem.assert_not_called()
        self.unfinished_imports.assert_called_once()
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)

    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    def test_remove_tenant_users_clean_slot_still_checks_running_import(
            self, get_attrs):
        # A clean slot is not reported reset while an import still runs.
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [8])
        self.node.save()
        self.unfinished_imports.return_value = {'JID_9'}
        get_attrs.return_value = {
            'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
            'Users.8.Privilege': 0, 'Users.8.SHA256Password': ''}
        with task_manager.acquire(
                self.context, self.node.uuid, shared=False) as task:
            self.assertRaisesRegex(
                exception.RedfishError, 'JID_9 is running',
                self.management.remove_tenant_users, task)
        self.node.refresh()
        self.assertEqual([8], self.node.driver_internal_info[
            drac_mgmt._TENANT_REMOVAL_PENDING])

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    def test_remove_tenant_users_retries_partial_batch(
            self, set_attrs, get_attrs, execute_oem):
        original = {'Users.8.UserName': 't-aaaaaaaaaaaa',
                    'Users.9.UserName': 't-bbbbbbbbbbbb'}
        removed = {'Users.8.UserName': '', 'Users.8.Enable': 'Disabled',
                   'Users.8.Privilege': 0, 'Users.8.IPMIKey': '',
                   'Users.9.UserName': '', 'Users.9.Enable': 'Disabled',
                   'Users.9.Privilege': 0, 'Users.9.IPMIKey': ''}
        partial = {**removed, 'Users.9.IPMIKey': 'leftover'}
        manager = mock.Mock()
        monitor = manager.import_system_configuration.return_value
        monitor.get_task.return_value = mock.Mock(
            task_state=sushy.TASK_STATE_COMPLETED,
            task_status=sushy.HEALTH_OK)
        execute_oem.side_effect = (
            lambda actual_task, name, operation: operation(manager))
        # Slot 8 resets completely, but slot 9 retains a hash. Slot 9 stays
        # tracked across retries, even with a blank username. Slot 8 is
        # clean, so retries do not import it again.
        for current, tracked in ((original, [8, 9]), (partial, [9])):
            get_attrs.side_effect = [current, partial]
            with task_manager.acquire(
                    self.context, self.node.uuid, shared=False) as task:
                self.assertRaisesRegex(
                    exception.RedfishError, 'remain after removal .*slot 9',
                    self._run_remove_tenant_users, task)
            self.node.refresh()
            self.assertEqual(tracked, self.node.driver_internal_info[
                drac_mgmt._TENANT_REMOVAL_PENDING])
        get_attrs.side_effect = [partial, removed]
        with task_manager.acquire(
                self.context, self.node.uuid, shared=False) as task:
            self._run_remove_tenant_users(task)
        self.node.refresh()
        self.assertNotIn(drac_mgmt._TENANT_REMOVAL_PENDING,
                         self.node.driver_internal_info)
        self.assertEqual(3, manager.import_system_configuration.call_count)
        calls = manager.import_system_configuration.call_args_list
        self.assertIn('Users.8#UserName', calls[0].args[0])
        for call in calls:
            self.assertIn('Users.9#UserName', call.args[0])
        for call in calls[1:]:
            self.assertNotIn('Users.8#UserName', call.args[0])
        self.assertEqual(3, set_attrs.call_count)
        self.assertEqual({'Users.8.Enable': 'Disabled',
                          'Users.9.Enable': 'Disabled'},
                         set_attrs.call_args_list[0].args[1])
        for call in set_attrs.call_args_list[1:]:
            self.assertEqual({'Users.9.Enable': 'Disabled',
                              'Users.9.UserName': mock.ANY}, call.args[1])
            self.assertTrue(tenant_user.is_tenant_username(
                call.args[1]['Users.9.UserName']))

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_mgmt, '_configure_user', autospec=True)
    def test_configure_tenant_user_rejects_partial_stale_reset(
            self, configure_user, set_attrs, get_attrs, execute_oem):
        self._tenant_credentials()
        current = {'Users.6.UserName': self.tenant_username,
                   'Users.6.Privilege': 1,
                   'Users.9.UserName': 't-aaaaaaaaaaaa'}
        removed = {'Users.9.UserName': '', 'Users.9.Enable': 'Disabled',
                   'Users.9.Privilege': 0, 'Users.9.IPMIKey': ''}
        for leftover in ({'Users.9.Privilege': 511},
                         {'Users.9.IPMIKey': 'leftover'}):
            with self.subTest(leftover=leftover):
                get_attrs.side_effect = [current, {**removed, **leftover}]
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    self.assertRaisesRegex(
                        exception.RedfishError, 'Tenant accounts remain',
                        self._run_configure_tenant_user, task,
                        role_name='Tenant', privileges=['Login'],
                        oem_privileges=[])
                self.node.refresh()
                self.assertEqual([9], self.node.driver_internal_info[
                    drac_mgmt._TENANT_REMOVAL_PENDING])
        configure_user.assert_not_called()
        self.assertEqual(2, execute_oem.call_count)
        self.assertTrue(all(call.args[1] == {'Users.9.Enable': 'Disabled'}
                            for call in set_attrs.call_args_list))

    @mock.patch.object(drac_utils, 'execute_oem_manager_method', autospec=True)
    @mock.patch.object(drac_utils, 'get_dell_attributes', autospec=True)
    @mock.patch.object(drac_utils, 'set_dell_attributes', autospec=True)
    @mock.patch.object(drac_mgmt, '_configure_user', autospec=True)
    def test_configure_tenant_user_retries_pending_selected_slot(
            self, configure_user, set_attrs, get_attrs, execute_oem):
        self._tenant_credentials()
        self.node.set_driver_internal_info(
            drac_mgmt._TENANT_REMOVAL_PENDING, [6])
        self.node.save()
        # An import may fail before or after clearing the username. Even
        # an account matching this project must finish its pending removal.
        for username in (self.tenant_username, ''):
            with self.subTest(username=username):
                partial = {'Users.6.UserName': username,
                           'Users.6.Enable': 'Disabled',
                           'Users.6.Privilege': 511,
                           'Users.6.IPMIKey': 'leftover'}
                get_attrs.side_effect = [partial, partial]
                with task_manager.acquire(
                        self.context, self.node.uuid, shared=False) as task:
                    self.assertRaisesRegex(
                        exception.RedfishError, 'Tenant accounts remain',
                        self._run_configure_tenant_user, task,
                        role_name='Tenant', privileges=['Login'],
                        oem_privileges=[])
        configure_user.assert_not_called()
        self.assertEqual(2, execute_oem.call_count)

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
