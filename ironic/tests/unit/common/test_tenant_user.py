# Copyright 2026 Rackspace Technology.
# All Rights Reserved.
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

"""Tests for the versioned tenant credential contract."""

import contextlib
import io
import json
import os
import tempfile
import unittest

from ironic.common import tenant_user


class TenantUserTestCase(unittest.TestCase):

    master = '0123456789abcdef0123456789abcdef'
    project = '3f1c9a7d52e4b6801234567890abcdef'

    def _master_file(self, contents):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'master')
        with open(path, 'w', encoding='utf-8', newline='') as stream:
            stream.write(contents)
        return path

    def _run_cli(self, *argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            try:
                tenant_user.main(list(argv))
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_known_vector(self):
        # Changing this vector changes every tenant password on the BMCs.
        self.assertEqual({
            'username': 't-3f1c9a7d52e4',
            'password': 'Kc8_jcqIp6XSk6FkzvRE0biw',
        }, tenant_user.derive_credentials(self.master, self.project))

    def test_project_id_normalization(self):
        expected = tenant_user.derive_credentials(self.master, self.project)
        for project in ('3f1c9a7d-52e4-b680-1234-567890abcdef',
                        '3F1C9A7D52E4B6801234567890ABCDEF',
                        ' 3f1c9a7d52e4b6801234567890abcdef '):
            with self.subTest(project=project):
                self.assertEqual(expected, tenant_user.derive_credentials(
                    self.master, project))

    def test_password_shape(self):
        for index in range(50):
            project = '%032x' % index
            with self.subTest(project=project):
                password = tenant_user.derive_credentials(
                    self.master, project)['password']
                self.assertEqual(24, len(password))
                self.assertLessEqual(set(password), set(tenant_user._ALPHABET))
                for chars in (tenant_user._UPPER, tenant_user._LOWER,
                              tenant_user._DIGITS, tenant_user._SPECIAL):
                    self.assertTrue(set(password) & set(chars))

    def test_separation(self):
        first = tenant_user.derive_credentials(self.master, self.project)
        other = tenant_user.derive_credentials(
            self.master, '0123456789abcdef0123456789abcdef')
        rotated = tenant_user.derive_credentials(
            self.master + 'x', self.project)
        self.assertNotEqual(first['password'], other['password'])
        self.assertNotEqual(first['username'], other['username'])
        self.assertNotEqual(first['password'], rotated['password'])
        self.assertEqual(first['username'], rotated['username'])

    def test_username_shape(self):
        username = tenant_user.derive_credentials(
            self.master, self.project)['username']
        self.assertLessEqual(len(username), 16)
        self.assertTrue(tenant_user.is_tenant_username(username))
        for value in ('t-3F1C9A7D52E4', 't-3f1c9a7d52e', 't-3f1c9a7d52e4a',
                      'root', 'uc-abc1234', '', None):
            with self.subTest(value=value):
                self.assertFalse(tenant_user.is_tenant_username(value))

    def test_invalid_inputs(self):
        for project in (None, '', 'tenant', '1234'):
            with self.subTest(project=project):
                self.assertRaises(ValueError, tenant_user.derive_credentials,
                                  self.master, project)
        for master in (None, '', 'short'):
            with self.subTest(master=master):
                self.assertRaises(ValueError, tenant_user.derive_credentials,
                                  master, self.project)

    def test_read_master_key_file_is_literal(self):
        master = ' $name ${drac.x} \\$ trailing\n'
        self.assertEqual(master, tenant_user.read_master_key_file(
            self._master_file(master)))

    def test_cli(self):
        code, out, err = self._run_cli(
            self.project, '--master-key-file', self._master_file(self.master))
        self.assertEqual(0, code)
        self.assertEqual(
            tenant_user.derive_credentials(self.master, self.project),
            json.loads(out))

    def test_cli_errors_do_not_echo_secrets(self):
        path = self._master_file('private-short-master')
        for argv in ((self.project, '--master-key-file', path),
                     ('bad', '--master-key-file', path),
                     (self.project, '--master-key-file', path + '-missing')):
            with self.subTest(argv=argv):
                code, out, err = self._run_cli(*argv)
                self.assertEqual(2, code)
                self.assertEqual('', out)
                self.assertIn('Cannot derive credentials', err)
                self.assertNotIn('private', err)
