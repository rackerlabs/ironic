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

"""Shared deterministic BMC credential derivation using only the stdlib."""

import hmac


def derive_digest(master_key, message):
    """Return HMAC-SHA256 bytes using a UTF-8 master key of 32+ characters.

    Callers supply their versioned, purpose-specific message as bytes and
    encode the digest in the format required by their account or protocol.
    The key is used literally, without decoding or stripping whitespace.
    """
    if not isinstance(master_key, str) or len(master_key) < 32:
        raise ValueError('Master key must contain at least 32 characters')
    return hmac.new(master_key.encode('utf-8'), message, 'sha256').digest()
