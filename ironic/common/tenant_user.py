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

"""Versioned, deterministic per-project BMC tenant credentials.

The conductor and credential lookup tools derive the same username and
password from a master key and a Keystone project ID, so no
per-project secret is stored anywhere. This module uses only the standard
library so lookup tools can run it without conductor configuration.
"""

import argparse
import json
import re
import secrets
import uuid

from ironic.common import bmc_credentials

# Tenant accounts are recognised by this username shape, so the step can
# remove a previous project's account without touching operator accounts.
USERNAME_PATTERN = re.compile(r't-[0-9a-f]{12}')

_UPPER = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
_LOWER = 'abcdefghijklmnopqrstuvwxyz'
_DIGITS = '0123456789'
_SPECIAL = '-_'
# 64 characters, so each digest byte maps to one character without bias.
_ALPHABET = _UPPER + _LOWER + _DIGITS + _SPECIAL
_PASSWORD_LENGTH = 24


def normalize_project_id(project_id):
    """Return the project ID as 32 lowercase hex characters."""
    if not isinstance(project_id, str):
        raise ValueError('A Keystone project ID is required')
    try:
        return uuid.UUID(project_id.strip()).hex
    except ValueError:
        raise ValueError('A Keystone project ID must be a UUID, with or '
                         'without dashes') from None


def is_tenant_username(username):
    """Return True if username has the shape of a derived tenant account."""
    return (isinstance(username, str)
            and USERNAME_PATTERN.fullmatch(username) is not None)


def placeholder_username():
    """Return a random username with the tenant account shape.

    Removal names blank slots with it so a failed reset stays recognisable.
    """
    return 't-' + secrets.token_hex(6)


def derive_credentials(master_key, project_id):
    """Derive the v1 tenant username and password for a project.

    The username is ``t-`` plus the first 12 hex characters of the project
    ID, which fits the 16-character iDRAC limit. The password is 24
    characters taken from HMAC-SHA256 of the UTF-8 master key over
    ``ironic-tenant-user:v1:password:<project hex>``. Its first four
    characters always include an uppercase letter, a lowercase letter, a
    digit and a special character so strict iDRAC password policies accept
    it. These inputs are a versioned contract: changing them changes every
    password already on the BMCs.
    """
    project = normalize_project_id(project_id)
    message = ('ironic-tenant-user:v1:password:%s' % project).encode('ascii')
    digest = bmc_credentials.derive_digest(master_key, message)
    classes = (_UPPER, _LOWER, _DIGITS, _SPECIAL)
    password = [chars[digest[i] % len(chars)]
                for i, chars in enumerate(classes)]
    password += [_ALPHABET[byte % len(_ALPHABET)]
                 for byte in digest[len(classes):_PASSWORD_LENGTH]]
    return {'username': 't-' + project[:12], 'password': ''.join(password)}


def read_master_key_file(path):
    """Read the master key literally, without interpolation or stripping."""
    if not path:
        raise ValueError('A tenant master key file is required')
    with open(path, encoding='utf-8', newline='') as stream:
        return stream.read()


def main(argv=None):
    """Print one project's tenant credentials as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project_id', help='Keystone project ID')
    parser.add_argument('--master-key-file', required=True,
                        help='File containing the tenant master key')
    args = parser.parse_args(argv)
    try:
        credentials = derive_credentials(
            read_master_key_file(args.master_key_file), args.project_id)
    except (OSError, ValueError):
        # The underlying error can carry the master key, so report a fixed
        # message.
        parser.error('Cannot derive credentials: check the master key file '
                     'and project ID')
    print(json.dumps(credentials))


if __name__ == '__main__':
    main()
