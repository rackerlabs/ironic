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
DRAC management interface
"""

import json
import re
import secrets
import time
import urllib.parse

from oslo_log import log as logging
import sushy

from ironic.common import boot_devices
from ironic.common import exception
from ironic.common.i18n import _
from ironic.common import metrics_utils
from ironic.common import snmpv3
from ironic.common import states
from ironic.common import tenant_user
from ironic.conductor import periodics
from ironic.conductor import utils as manager_utils
from ironic.conf import CONF
from ironic.drivers import base
from ironic.drivers.modules import deploy_utils
from ironic.drivers.modules.drac import client_trust
from ironic.drivers.modules.drac import utils as drac_utils
from ironic.drivers.modules import inspect_utils
from ironic.drivers.modules.redfish import management as redfish_management
from ironic.drivers.modules.redfish import utils as redfish_utils


LOG = logging.getLogger(__name__)

METRICS = metrics_utils.get_metrics_logger(__name__)

# This dictionary is used to map boot device names between two (2) name
# spaces. The name spaces are:
#
#     1) ironic boot devices
#     2) iDRAC boot sources
#
# Mapping can be performed in both directions.
#
# The keys are ironic boot device types. Each value is a list of strings
# that appear in the identifiers of iDRAC boot sources.
#
# The iDRAC represents boot sources with class DCIM_BootSourceSetting
# [1]. Each instance of that class contains a unique identifier, which
# is called an instance identifier, InstanceID,
#
# An InstanceID contains the Fully Qualified Device Descriptor (FQDD) of
# the physical device that hosts the boot source [2].
#
# [1] "Dell EMC BIOS and Boot Management Profile", Version 4.0.0, July
#     10, 2017, Section 7.2 "Boot Management", pp. 44-47 --
#     http://en.community.dell.com/techcenter/extras/m/white_papers/20444495/download
# [2] "Lifecycle Controller Version 3.15.15.15 User's Guide", Dell EMC,
#     2017, Table 13, "Easy-to-use Names of System Components", pp. 71-74 --
#     http://topics-cdn.dell.com/pdf/idrac9-lifecycle-controller-v3.15.15.15_users-guide2_en-us.pdf
_BOOT_DEVICES_MAP = {
    boot_devices.DISK: ['AHCI', 'Disk', 'RAID'],
    boot_devices.PXE: ['NIC'],
    boot_devices.CDROM: ['Optical'],
}

_DRAC_BOOT_MODES = ['Bios', 'Uefi']

# BootMode constant
_NON_PERSISTENT_BOOT_MODE = 'OneTime'

# Clear job id's constant
_CLEAR_JOB_IDS = 'JID_CLEARALL'

# Clean steps constant
_CLEAR_JOBS_CLEAN_STEPS = ['clear_job_queue', 'known_good_state']

# iDRAC supports up to three NTP servers and two static IPv4 DNS servers.
_MAX_NTP_SERVERS = 3
_MAX_DNS_SERVERS = 2
_MAX_OIDC_PROVIDERS = 16
# driver_internal_info key holding the state of an in-progress OIDC
# registration that the periodic task polls.
_OIDC_REGISTRATION_INFO = 'oidc_registration'

# iDRAC9 holds the factory root administrator account in slot 2, so this step
# must never program slots 1 or 2. SNMPv3 uses slots 3-5; configure_tenant_user
# owns 6-16, so SNMPv3 can never overwrite a tenant account.
_MIN_IDRAC_USER_SLOT = 3
_MAX_SNMPV3_USER_SLOT = 5
_MAX_IDRAC_USER_SLOT = 16

# Valid SNMPv3 protocol choices as presented by the iDRAC DellAttributes API.
_SNMPV3_AUTH_PROTOCOLS = ('SHA', 'MD5', 'None', 'SHA-384', 'SHA-512')
_SNMPV3_PRIVACY_PROTOCOLS = ('AES', 'DES', 'None', 'AES-256')
# Key in node.extra under which drivers publish the non-secret SNMPv3
# handoff: {'username', 'auth_protocol', 'privacy_protocol'}. node.extra is
# operator-writable, so consumers must treat it as a hint, not a secret store.
NODE_EXTRA_KEY = 'snmpv3'

# Slots 1-5 are reserved for operator-managed accounts; tenants use 6-16.
_TENANT_USER_SLOTS = range(6, _MAX_IDRAC_USER_SLOT + 1)

# Revoke tenant access before erase_devices_metadata (99).
_REMOVE_TENANT_USERS_PRIORITY = 100

# Returned by _finished_reset_job when the Dell job no longer exists.
_RESET_JOB_GONE = object()
# Dell job states of an import that has not finished yet.
_UNFINISHED_JOB_STATES = ('New', 'Scheduled', 'Running', 'Paused')
# Per-user attribute name endings that hold credential material.
_TENANT_SECRET_SUFFIXES = ('Key', 'PasswordSalt', 'SHA256Password')
# iDRAC10 Role values of an unused account (lower case). Deleting an
# account on iDRAC10 1.30 restores ReadOnly. Only checked once the slot
# is blank and disabled, so a named or enabled ReadOnly account remains.
_EMPTY_ROLES = ('', 'none', 'readonly')
_TENANT_REMOVAL_PENDING = 'tenant_user_removal_pending'
_TENANT_REMOVAL_TASK = 'tenant_user_removal_task'
# The last import submitted for this node. Unlike the task marker, it
# survives a failed step, so a retry can follow an import still running.
_TENANT_REMOVAL_LAST_IMPORT = 'tenant_user_removal_last_import'
_TENANT_STEPS = ('configure_tenant_user', 'remove_tenant_users')
_TENANT_WAIT_STATES = frozenset([states.CLEANWAIT, states.DEPLOYWAIT,
                                 states.SERVICEWAIT])
# Clearing UserName through DellAttributes leaves password hashes behind.
# On iDRAC9, a Server Configuration Profile import resets all settings for
# the user. iDRAC10 rejects this import (SYS067) and deletes accounts
# instead.
_TENANT_RESET_PROFILE = (
    '<SystemConfiguration><Component FQDD="iDRAC.Embedded.1">'
    '%s</Component></SystemConfiguration>')
_TENANT_RESET_USER = (
    '<Attribute Name="Users.%(slot)d#UserName"></Attribute>'
    '<Attribute Name="Users.%(slot)d#Enable">Disabled</Attribute>')

# iDRAC9 per-user privilege bits (iDRAC.Users.Privilege). ConfigureSelf has
# no independently configurable bit in this interface.
_IDRAC9_PRIVILEGES = {
    'Login': 0x001,
    'ConfigureManager': 0x002,
    'ConfigureUsers': 0x004,
    'ConfigureComponents': 0x010,
    'ConfigureSelf': 0,
}
_IDRAC9_OEM_PRIVILEGES = {
    'ClearLogs': 0x008,
    'AccessVirtualConsole': 0x020,
    'AccessVirtualMedia': 0x040,
    'TestAlerts': 0x080,
    'ExecuteDebugCommands': 0x100,
}


def _validate_snmpv3_slot(slot):
    if (not isinstance(slot, int)
            or isinstance(slot, bool)
            or not _MIN_IDRAC_USER_SLOT <= slot <= _MAX_SNMPV3_USER_SLOT):
        raise exception.InvalidParameterValue(
            _('slot must be an integer from %(min)d to %(max)d')
            % {'min': _MIN_IDRAC_USER_SLOT, 'max': _MAX_SNMPV3_USER_SLOT})


def _derive_tenant_credentials(node):
    """Derive the tenant account for the node's lessee project."""
    # Owner is often the infrastructure project, so it never gets an account.
    project_id = node.lessee
    if not project_id:
        raise exception.InvalidParameterValue(
            _('Node %s has no lessee project for a tenant account')
            % node.uuid)
    path = CONF.drac.tenant_master_key_file
    if not path:
        raise exception.InvalidParameterValue(
            _('[drac]tenant_master_key_file is required for '
              'configure_tenant_user'))
    try:
        master_key = tenant_user.read_master_key_file(path)
    except OSError as exc:
        raise exception.InvalidParameterValue(
            _('Unable to read [drac]tenant_master_key_file: %s')
            % exc.strerror) from None
    except UnicodeDecodeError:
        raise exception.InvalidParameterValue(
            _('[drac]tenant_master_key_file does not contain valid '
              'UTF-8')) from None
    try:
        return tenant_user.derive_credentials(master_key, project_id)
    except ValueError as exc:
        # Messages name the failed input, never the master key.
        raise exception.InvalidParameterValue(str(exc)) from None


def _tenant_slots(node, current):
    """Find tenant accounts, including slots with an unfinished removal.

    A pending slot that now holds a non-tenant account is skipped; its
    marker is dropped when the next removal is recorded.
    """
    slots = {slot for slot in _TENANT_USER_SLOTS
             if tenant_user.is_tenant_username(
                 current.get('Users.%d.UserName' % slot))}
    for slot in node.driver_internal_info.get(_TENANT_REMOVAL_PENDING, []):
        username = current.get('Users.%d.UserName' % slot)
        if username != '' and not tenant_user.is_tenant_username(username):
            LOG.warning('Dropping pending tenant removal for slot %(slot)d '
                        'on node %(node)s: it no longer contains a tenant '
                        'account or an empty username',
                        {'slot': slot, 'node': node.uuid})
            continue
        slots.add(slot)
    return sorted(slots)


def _check_reset_task(monitor):
    """Raise unless the SCP import task finished successfully."""
    reset_task = monitor.get_task()
    if (reset_task.task_state == sushy.TASK_STATE_COMPLETED
            and reset_task.task_status in (sushy.HEALTH_OK,
                                           sushy.HEALTH_WARNING)):
        return
    messages = [m.message for m in (reset_task.messages or [])
                if m.message is not None]
    raise exception.RedfishError(
        error=_('Tenant account reset import did not complete '
                '(state %(state)s, status %(status)s): %(messages)s') %
        {'state': reset_task.task_state, 'status': reset_task.task_status,
         'messages': ', '.join(messages)})


def _tenant_slot_reset_remains(applied, slot):
    """Whether a slot still holds a tenant name, grants or secrets."""
    prefix = 'Users.%d.' % slot
    if (applied.get(prefix + 'UserName') != ''
            or applied.get(prefix + 'Enable') != 'Disabled'
            or not _same_attribute(0, applied.get(prefix + 'Privilege', 0))):
        return True
    # iDRAC10 grants access through Role, not Privilege.
    role = applied.get(prefix + 'Role')
    if role is not None and role.lower() not in _EMPTY_ROLES:
        return True
    # Any non-empty value fails the check, including a masked placeholder:
    # a leftover credential must never be reported as removed.
    return any(value for key, value in applied.items()
               if key.startswith(prefix)
               and key.endswith(_TENANT_SECRET_SUFFIXES))


def _exposes_user_attribute(current, name):
    """Whether Dell attributes expose a per-user attribute in slots 6-16."""
    return any('Users.%d.%s' % (slot, name) in current
               for slot in _TENANT_USER_SLOTS)


def _delete_tenant_accounts(task, slots, current):
    """Disable, then delete tenant accounts through AccountService.

    iDRAC10 rejects the SCP reset (SYS067), but a Redfish DELETE resets
    the slot to its unused defaults synchronously.
    """
    disable = {'Users.%d.Enable' % slot: 'Disabled' for slot in slots
               if current.get('Users.%d.UserName' % slot) != ''}
    if disable:
        drac_utils.set_dell_attributes(task, disable, target='iDRAC')
    system = redfish_utils.get_system(task.node)
    conn = system._conn
    try:
        service_uri = system.root.json['AccountService']['@odata.id']
        accounts_uri = conn.get(service_uri).json()['Accounts']['@odata.id']
        members = {member['@odata.id'].rstrip('/').rsplit('/', 1)[-1]:
                   member['@odata.id']
                   for member in conn.get(accounts_uri).json()['Members']}
        for slot in slots:
            if not _tenant_slot_reset_remains(current, slot):
                # Deleted by an earlier, partly failed attempt; firmware
                # may reject a DELETE of an unused account.
                continue
            uri = members[str(slot)]
            account = conn.get(uri).json()
            username = account.get('UserName')
            # Recheck ownership right before the delete.
            if (account.get('Id') != str(slot)
                    or (username != ''
                        and not tenant_user.is_tenant_username(username))):
                raise exception.RedfishError(
                    error=_('Account %s is not a tenant account') % uri)
            conn.delete(uri)
    except (sushy.exceptions.SushyError, KeyError, ValueError) as exc:
        raise exception.RedfishError(
            error=_('Failed to delete tenant accounts for node %(node)s: '
                    '%(error)s') % {'node': task.node.uuid,
                                    'error': str(exc)}) from None


def _remove_tenant_accounts(task, slots, current):
    """Disable, then reset tenant slots including credentials and grants.

    On iDRAC10 (per-user Role), delete the accounts and verify at once.
    On iDRAC9, submit one Server Configuration Profile import and persist
    its monitor; the periodic task verifies the reset. Slots stay pending
    until the reset is verified. ``slots`` must include every pending slot
    that still needs a reset.

    :returns: True if an import was submitted and the step must wait,
        False if the slots were reset or there was nothing to reset.
    """
    node = task.node
    if not slots:
        # Discard markers of slots that _tenant_slots dropped.
        if _TENANT_REMOVAL_PENDING in node.driver_internal_info:
            node.del_driver_internal_info(_TENANT_REMOVAL_PENDING)
            node.save()
        return False
    if node.driver_internal_info.get(_TENANT_REMOVAL_PENDING) != slots:
        # Persist before BMC writes: a partial reset can erase the username
        # used to identify this account on the next cleaning/deployment retry.
        node.set_driver_internal_info(_TENANT_REMOVAL_PENDING, slots)
        node.save()
    if _exposes_user_attribute(current, 'Role'):
        _delete_tenant_accounts(task, slots, current)
        _verify_tenant_account_reset(task, slots)
        node.del_driver_internal_info(_TENANT_REMOVAL_PENDING)
        node.save()
        return False
    # Revoke access first. Accounts that still have a username are disabled
    # before the job queue check, so they stay disabled while we follow an
    # earlier import that does not cover them, or fail on another import.
    named = {'Users.%d.Enable' % slot: 'Disabled' for slot in slots
             if current.get('Users.%d.UserName' % slot) != ''}
    if named:
        drac_utils.set_dell_attributes(task, named, target='iDRAC')
    # Never run two imports at once: follow this node's last import if it
    # is still running, and refuse to start while another import runs.
    running = _unfinished_imports(task)
    last = node.driver_internal_info.get(_TENANT_REMOVAL_LAST_IMPORT)
    if last and _job_id(last['uri']) in running:
        LOG.info('Following tenant account reset import %(uri)s still '
                 'running on node %(node)s',
                 {'uri': last['uri'], 'node': node.uuid})
        node.set_driver_internal_info(_TENANT_REMOVAL_TASK, dict(last))
        node.save()
        return True
    if running:
        raise exception.RedfishError(
            error=_('Server Configuration Profile import %(jobs)s is '
                    'running on node %(node)s; wait for it to finish or '
                    'run clear_job_queue, then retry') %
            {'jobs': ', '.join(sorted(running)), 'node': node.uuid})
    # Skip slots an earlier import already reset, for example when it
    # finished but its step timed out. Only after the import check above,
    # so a slot is never reported reset while an import is still running.
    todo = [slot for slot in slots
            if _tenant_slot_reset_remains(current, slot)]
    if todo != slots:
        slots = todo
        if slots:
            node.set_driver_internal_info(_TENANT_REMOVAL_PENDING, slots)
        else:
            node.del_driver_internal_info(_TENANT_REMOVAL_PENDING)
        node.save()
        if not slots:
            return False
    # An SCP import leaves grants and hashes intact if UserName is already
    # empty. Give blank pending slots a tenant-shaped name so the import
    # actually resets them. Set the name and disable together: firmware may
    # reject disabling an unnamed slot. Pending markers survive either write.
    blank = {}
    for slot in slots:
        prefix = 'Users.%d.' % slot
        if current.get(prefix + 'UserName') == '':
            blank[prefix + 'Enable'] = 'Disabled'
            blank[prefix + 'UserName'] = tenant_user.placeholder_username()
    if blank:
        drac_utils.set_dell_attributes(task, blank, target='iDRAC')
    profile = _TENANT_RESET_PROFILE % ''.join(
        _TENANT_RESET_USER % {'slot': slot} for slot in slots)

    monitor = drac_utils.execute_oem_manager_method(
        task, 'reset tenant account',
        lambda manager: manager.import_system_configuration(profile))
    # Persist at once so a restart or retry follows this import. If the
    # conductor stops before this save, the next attempt finds the import
    # in the job queue and refuses to start another.
    reset = {'uri': monitor.task_monitor_uri, 'slots': slots}
    node.set_driver_internal_info(_TENANT_REMOVAL_TASK, reset)
    node.set_driver_internal_info(_TENANT_REMOVAL_LAST_IMPORT, reset)
    node.save()
    return True


def _job_id(uri):
    """Return the Dell job ID (JID) named by an import task URI."""
    return uri.rstrip('/').rsplit('/', 1)[-1]


def _unfinished_imports(task):
    """Return the IDs of unfinished SCP import jobs in the iDRAC queue.

    :raises: RedfishError if the job queue cannot be read; an import may
        be running, so no new one is started.
    """
    def read_jobs(manager):
        # The pinned Sushy (1d8fe9b) only lists unfinished job IDs, without
        # the job type, so read the expanded queue directly.
        jobs = manager.job_collection
        return jobs._conn.get(
            jobs._path.rstrip('/') + '?$expand=.($levels=1)').json()['Members']

    try:
        members = drac_utils.execute_oem_manager_method(
            task, 'read iDRAC job queue', read_jobs)
    except (exception.RedfishError, sushy.exceptions.SushyError,
            KeyError, TypeError, ValueError) as exc:
        raise exception.RedfishError(
            error=_('Unable to check node %(node)s for running Server '
                    'Configuration Profile imports: %(error)s') %
            {'node': task.node.uuid, 'error': exc}) from None
    return {job.get('Id') for job in members
            if job.get('JobType') == 'ImportConfiguration'
            and job.get('JobState') in _UNFINISHED_JOB_STATES}


def _finished_reset_job(task, uri):
    """Return the JSON of a running or finished Dell reset job.

    Some firmware answers the task monitor with HTTP 400 once the import
    has failed. The Dell job, named by the task's JID, still reports the
    outcome. Returns _RESET_JOB_GONE if the job no longer exists, and None
    if the job state is unknown or cannot be read.
    """
    job_id = _job_id(uri)

    def read_job(manager):
        # The pinned Sushy (1d8fe9b) has no DellJobCollection.get_job, so
        # read the job through the collection's private connector and path.
        # Switch to get_job once the pinned Sushy provides it.
        jobs = manager.job_collection
        try:
            return jobs._conn.get(
                jobs._path.rstrip('/') + '/' + job_id).json()
        except sushy.exceptions.ResourceNotFoundError:
            # Deleted, for example by clear_job_queue; nothing is running.
            return _RESET_JOB_GONE

    try:
        job = drac_utils.execute_oem_manager_method(
            task, 'read tenant account reset job', read_job)
    except (exception.RedfishError, sushy.exceptions.SushyError,
            ValueError) as exc:
        LOG.debug('Unable to read tenant account reset job %(job)s for node '
                  '%(node)s: %(error)s',
                  {'job': job_id, 'node': task.node.uuid, 'error': exc})
        return None
    if job is _RESET_JOB_GONE:
        return job
    if isinstance(job, dict) and job.get('JobState') in (
            'Running', 'Completed', 'CompletedWithErrors', 'Failed',
            'RebootFailed'):
        return job
    return None


def _discard_tenant_task(node):
    """Drop a task marker left by an attempt that no longer runs.

    A step is only entered with the marker set after its earlier attempt
    ended without clearing it, for example on a callback timeout. The
    removal then checks the job queue and follows that import if it is
    still running.
    """
    if _TENANT_REMOVAL_TASK in node.driver_internal_info:
        node.del_driver_internal_info(_TENANT_REMOVAL_TASK)
        node.save()


def _waiting_tenant_reset(node):
    """Return the saved reset import if a tenant step is waiting on it."""
    step = node.clean_step or node.service_step or node.deploy_step or {}
    if step.get('step') in _TENANT_STEPS:
        return node.driver_internal_info.get(_TENANT_REMOVAL_TASK)
    return None


def _verify_tenant_account_reset(task, slots):
    """Raise if any slot still holds a tenant name, grants or secrets."""
    applied = drac_utils.get_dell_attributes(task, target='iDRAC')
    for slot in slots:
        if _tenant_slot_reset_remains(applied, slot):
            raise exception.RedfishError(
                error=_('Tenant accounts remain after removal '
                        '(slot %d)') % slot)


def _validate_tenant_args(role_name, privileges, oem_privileges):
    """Validate the tenant runbook arguments without reading credentials.

    :raises: InvalidParameterValue
    """
    if (not isinstance(role_name, str)
            or not re.fullmatch(r'[A-Za-z0-9_-]+', role_name)):
        raise exception.InvalidParameterValue(
            _('role_name must contain only ASCII letters, digits, '
              'underscores or hyphens'))
    if role_name.lower() in ('administrator', 'operator', 'readonly'):
        raise exception.InvalidParameterValue(
            _('role_name %s is a built-in BMC role and cannot be '
              'modified') % role_name)
    for name, values in (('privileges', privileges),
                         ('oem_privileges', oem_privileges)):
        if (not isinstance(values, list)
                or any(not isinstance(value, str) for value in values)):
            raise exception.InvalidParameterValue(
                _('%s must be a list of privilege names') % name)
    if not privileges:
        raise exception.InvalidParameterValue(
            _('privileges must not be empty'))


def _select_tenant_slot(current, username):
    """Reuse the account or choose the first free slot from 6-16."""
    for slot in _TENANT_USER_SLOTS:
        if _same_attribute(username, current.get('Users.%d.UserName' % slot)):
            return slot
    for slot in _TENANT_USER_SLOTS:
        if current.get('Users.%d.UserName' % slot) == '':
            return slot
    raise exception.InvalidParameterValue(
        _('No free tenant user slot available in slots 6-16'))


def _tenant_base_attributes(prefix):
    """Attributes that lock the tenant account to interactive/Redfish use."""
    return {
        prefix + 'Enable': 'Enabled',
        prefix + 'IpmiLanPrivilege': 'No Access',
        prefix + 'IpmiSerialPrivilege': 'No Access',
        prefix + 'SolEnable': 'Disabled',
        prefix + 'ProtocolEnable': 'Disabled',
        prefix + 'EnableSNMPv3Passphrase': 'Disabled',
    }


def _same_attribute(expected, actual):
    """Compare a BMC attribute tolerating int/str and case differences."""
    if isinstance(expected, int) and isinstance(actual, str):
        try:
            return int(actual, 0) == expected
        except ValueError:
            return False
    if isinstance(expected, str) and isinstance(actual, str):
        return expected.lower() == actual.lower()
    return expected == actual


def _configure_user(task, slot, username, password, attributes):
    """Set credentials before applying dependent iDRAC account attributes."""
    prefix = 'Users.%d.' % slot
    drac_utils.set_dell_attributes(task, {
        prefix + 'UserName': username,
        prefix + 'Password': password,
    }, target='iDRAC')
    drac_utils.set_dell_attributes(task, attributes, target='iDRAC')


def _created_role_uri(response, roles_uri, role_name):
    """Return the URI of a role created by POST to the Roles collection.

    Prefer the Location header, then the body's @odata.id, and only build
    the URI from the role name when the BMC returns neither.
    """
    location = response.headers.get('Location')
    if location:
        # Location may be an absolute URL; the connector expects a path.
        return urllib.parse.urlsplit(location).path
    try:
        body = response.json()
    except ValueError:
        body = {}
    if isinstance(body, dict) and body.get('@odata.id'):
        return body['@odata.id']
    return roles_uri.rstrip('/') + '/' + role_name


def _configure_tenant_role(task, role_name, privileges, oem_privileges):
    """Create or update the iDRAC10 tenant role with explicit permissions."""
    system = redfish_utils.get_system(task.node)
    conn = system._conn
    try:
        service_uri = system.root.json['AccountService']['@odata.id']
        service = conn.get(service_uri).json()
        roles_uri = service['Roles']['@odata.id']
        roles = conn.get(roles_uri).json()['Members']
        role_uri = None
        for member in roles:
            role = conn.get(member['@odata.id']).json()
            if role['RoleId'].lower() == role_name.lower():
                role_uri = member['@odata.id']
                break
        settings = {'AssignedPrivileges': privileges,
                    'OemPrivileges': oem_privileges}
        if role_uri:
            # Only built-in roles report IsPredefined; a role that omits
            # it is a custom role.
            if role.get('IsPredefined', False):
                raise exception.InvalidParameterValue(
                    _('role_name %s is a built-in BMC role and cannot be '
                      'modified') % role_name)
            conn.patch(role_uri, data=settings)
        else:
            response = conn.post(roles_uri,
                                 data={'RoleId': role_name, **settings})
            role_uri = _created_role_uri(response, roles_uri, role_name)
        applied = conn.get(role_uri).json()
        # Require exact permissions so stale or unexpected grants fail
        # readback.
        if any(set(applied.get(key, [])) != set(value)
               for key, value in settings.items()):
            raise exception.RedfishError(
                error=_('Tenant role permissions do not match readback'))
    except (sushy.exceptions.SushyError, KeyError, ValueError) as exc:
        raise exception.RedfishError(
            error=_('Failed to configure tenant role for node %(node)s: '
                    '%(error)s') % {'node': task.node.uuid,
                                    'error': str(exc)}) from None


def _idrac9_user_privilege(privileges, oem_privileges):
    """Translate explicit role privileges to the iDRAC9 per-user bitmask."""
    privilege = 0
    for names, bits in ((privileges, _IDRAC9_PRIVILEGES),
                        (oem_privileges, _IDRAC9_OEM_PRIVILEGES)):
        for name in names:
            if name not in bits:
                raise exception.InvalidParameterValue(
                    _('Unsupported iDRAC9 privilege: %s') % name)
            privilege |= bits[name]
    return privilege


def _set_snmpv3_extra(task, value):
    """Set, or with None remove, the SNMPv3 handoff in node.extra."""
    extra = dict(task.node.extra)
    if value is None:
        if NODE_EXTRA_KEY not in extra:
            return
        del extra[NODE_EXTRA_KEY]
    else:
        extra[NODE_EXTRA_KEY] = value
    task.node.extra = extra
    task.node.save()


def _read_snmpv3_user(task, prefix, username):
    """Read back a configured SNMPv3 user and return its protocols.

    :raises: RedfishError naming each attribute that is not as expected.
    :returns: tuple of (auth_protocol, privacy_protocol) as applied.
    """
    applied = drac_utils.get_dell_attributes(task, target='iDRAC')
    checks = {
        'UserName': applied.get(prefix + 'UserName') == username,
        'Enable': applied.get(prefix + 'Enable') == 'Enabled',
        'ProtocolEnable': applied.get(prefix + 'ProtocolEnable') == 'Enabled',
        'EnableSNMPv3Passphrase':
            applied.get(prefix + 'EnableSNMPv3Passphrase') == 'Enabled',
        'AuthenticationProtocol': applied.get(
            prefix + 'AuthenticationProtocol') in _SNMPV3_AUTH_PROTOCOLS,
        'PrivacyProtocol': applied.get(
            prefix + 'PrivacyProtocol') in _SNMPV3_PRIVACY_PROTOCOLS,
    }
    bad = [name for name, ok in checks.items() if not ok]
    if bad:
        raise exception.RedfishError(
            error=_('BMC SNMPv3 user readback is incomplete or disabled: '
                    '%s') % ', '.join(bad))
    return (applied[prefix + 'AuthenticationProtocol'],
            applied[prefix + 'PrivacyProtocol'])


_ADD_CLIENT_TRUST_ARGSINFO: dict[str, base.ArgInfo] = {
    'certificate': {
        'description': 'PEM public certificates for outbound HTTPS trust',
        'required': True,
    },
}


_SET_NTP_ARGSINFO = {
    'ntp_servers': {
        'description': (
            'A list of up to three NTP server addresses to configure on the '
            'iDRAC.'),
        'required': True,
    },
    'enable_ntp': {
        'description': (
            'Whether to enable NTP time synchronisation. Defaults to True.'),
        'required': False,
    },
    'timezone': {
        'description': (
            'Optional iDRAC timezone string, e.g. "US/Central".'),
        'required': False,
    },
    'extra_attributes': {
        'description': (
            'Optional dict of raw Dell OEM attribute name/value pairs '
            'merged into the PATCH, for iDRAC firmware whose attribute '
            'names differ.'),
        'required': False,
    },
}

_SET_DNS_ARGSINFO = {
    'dns_servers': {
        'description': (
            'A list of up to two static IPv4 DNS server addresses to '
            'configure on the iDRAC.'),
        'required': True,
    },
    'dns_domain_name': {
        'description': (
            'Optional DNS domain name to set on the iDRAC.'),
        'required': False,
    },
    'extra_attributes': {
        'description': (
            'Optional dict of raw Dell OEM attribute name/value pairs '
            'merged into the PATCH, for iDRAC firmware whose attribute '
            'names differ.'),
        'required': False,
    },
}

_SET_OIDC_ARGSINFO = {
    'discovery_url': {
        'description': (
            'The OpenID Connect provider discovery URL '
            '(.well-known/openid-configuration). If omitted, '
            '[drac]oidc_discovery_url is used.'),
        'required': False,
    },
    'initial_access_token': {
        'description': (
            'The RFC 7591 initial access token used by iDRAC to register '
            'itself with the provider. If omitted, '
            '[drac]oidc_initial_access_token is used. Passing this value as '
            'a step argument stores it in Ironic step state.'),
        'required': False,
    },
    'https_certificate': {
        'description': (
            'The PEM-encoded CA certificate used to validate the provider. '
            'If omitted, the contents of the file named by '
            '[drac]oidc_https_certificate_file are used, if set.'),
        'required': False,
    },
    'name': {
        'description': (
            'A display name for the OpenID Connect provider entry.'),
        'required': False,
    },
    'enable_oidc': {
        'description': (
            'Whether to enable this OpenID Connect provider. Defaults to '
            'True.'),
        'required': False,
    },
    'provider_index': {
        'description': (
            'Which iDRAC OpenIDConnectServer slot to program (1-based). '
            'Defaults to 1.'),
        'required': False,
    },
    'registration_timeout': {
        'description': (
            'Seconds to wait for iDRAC dynamic client registration to '
            'finish. Defaults to 600.'),
        'required': False,
    },
    'extra_attributes': {
        'description': (
            'Optional dict of raw Dell OEM attribute name/value pairs '
            'merged into the PATCH, for iDRAC firmware whose attribute '
            'names differ.'),
        'required': False,
    },
}


_CONFIGURE_SNMPV3_USER_ARGSINFO = {
    'username': {
        'description': (
            'Username for the iDRAC local account. If omitted, '
            '[drac]snmpv3_username is used; if that is also unset, the '
            'step derives a name of the form "<prefix>-<lowercase service '
            'tag>" (prefix from [drac]snmpv3_username_prefix, default uc), '
            'using the Dell service tag read from the inspection inventory '
            'serial number.'),
        'required': False,
    },
    'slot': {
        'description': (
            'iDRAC local user slot to program (%(min)d-%(max)d). Slots 1 '
            'and 2 are reserved (slot 2 holds the factory root account on '
            'iDRAC9) and slots 6-16 belong to configure_tenant_user. '
            'Default 3.'
            % {'min': _MIN_IDRAC_USER_SLOT, 'max': _MAX_SNMPV3_USER_SLOT}),
        'required': False,
    },
    'auth_protocol': {
        'description': (
            'SNMPv3 authentication protocol. One of: %(choices)s. '
            'Default "SHA".'
            % {'choices': ', '.join(_SNMPV3_AUTH_PROTOCOLS)}),
        'required': False,
    },
    'privacy_protocol': {
        'description': (
            'SNMPv3 privacy (encryption) protocol. One of: %(choices)s. '
            'Default "AES".'
            % {'choices': ', '.join(_SNMPV3_PRIVACY_PROTOCOLS)}),
        'required': False,
    },
    'extra_attributes': {
        'description': (
            'Optional dict of raw Dell OEM attribute name/value pairs '
            'merged into the PATCH. Users.* attributes are prohibited; '
            'account settings and secrets are managed by this step.'),
        'required': False,
    },
}

_CONFIGURE_TENANT_USER_ARGSINFO: dict[str, base.ArgInfo] = {
    'role_name': {
        'description': 'Name of the custom iDRAC10 role to create or update. '
                       'Required but not used on iDRAC9, which applies '
                       'privileges directly to the user.',
        'required': True,
    },
    'privileges': {
        'description': 'List of Redfish privileges. Replaces role privileges '
                       'on iDRAC10 or per-user privileges on iDRAC9.',
        'required': True,
    },
    'oem_privileges': {
        'description': 'List of Dell OEM privileges. Replaces role OEM '
                       'privileges on iDRAC10 or per-user OEM privileges '
                       'on iDRAC9.',
        'required': True,
    },
}


def _bool_to_idrac(value):
    """Map a Python boolean to the iDRAC 'Enabled'/'Disabled' string."""
    return 'Enabled' if value else 'Disabled'


# Character classes for the throwaway iDRAC login password. The special set is
# restricted to characters iDRAC accepts in local passwords.
_PASSWORD_UPPER = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
_PASSWORD_LOWER = 'abcdefghijklmnopqrstuvwxyz'
_PASSWORD_DIGITS = '0123456789'
_PASSWORD_SPECIAL = '!@#$%^&*()-_=+'
_PASSWORD_ALPHABET = (_PASSWORD_UPPER + _PASSWORD_LOWER
                      + _PASSWORD_DIGITS + _PASSWORD_SPECIAL)
# iDRAC enforces complexity; 24 characters comfortably exceeds the minimum
# while staying well under the maximum length.
_PASSWORD_LENGTH = 24


def _generate_login_password():
    """Return a throwaway iDRAC local login password.

    The password is generated with the ``secrets`` CSPRNG and is guaranteed to
    contain at least one uppercase letter, one lowercase letter, one digit and
    one allowed special character so that it satisfies strict iDRAC complexity
    policies. It is used only to create the local slot and is never logged or
    reused; SNMP polling uses the derived passphrases instead.
    """
    chars = [
        secrets.choice(_PASSWORD_UPPER),
        secrets.choice(_PASSWORD_LOWER),
        secrets.choice(_PASSWORD_DIGITS),
        secrets.choice(_PASSWORD_SPECIAL),
    ]
    chars += [secrets.choice(_PASSWORD_ALPHABET)
              for _unused in range(_PASSWORD_LENGTH - len(chars))]
    # Shuffle with the CSPRNG so the guaranteed classes are not positional.
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]
    return ''.join(chars)


def _validate_server_list(name, values, maximum, required):
    """Validate an ordered list of BMC network-service endpoints."""
    if not isinstance(values, list):
        raise exception.InvalidParameterValue(
            _('%(name)s must be a list of server addresses') % {'name': name})
    if len(values) > maximum:
        raise exception.InvalidParameterValue(
            _('%(name)s supports at most %(maximum)d server addresses') %
            {'name': name, 'maximum': maximum})
    if required and not values:
        raise exception.InvalidParameterValue(
            _('%(name)s must contain at least one server address') %
            {'name': name})
    if any(not isinstance(value, str) or not value.strip()
           for value in values):
        raise exception.InvalidParameterValue(
            _('%(name)s entries must be non-empty strings') % {'name': name})


def _read_oidc_https_certificate_file():
    """Read the file named by [drac]oidc_https_certificate_file.

    The file is read on every call so that its contents can be changed
    without restarting the conductor.

    :raises: InvalidParameterValue if the file cannot be read.
    :returns: the file contents, or None if the option is unset or empty.
    """
    path = CONF.drac.oidc_https_certificate_file
    if not path:
        return None
    try:
        with open(path, encoding='utf-8') as cert_file:
            return cert_file.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise exception.InvalidParameterValue(
            _('Unable to read [drac]oidc_https_certificate_file '
              '%(path)s: %(error)s') % {'path': path, 'error': exc})


def _merge_extra_attributes(attributes, extra_attributes):
    """Merge caller-supplied raw Dell OEM attributes over computed ones."""
    if extra_attributes is None:
        return
    if not isinstance(extra_attributes, dict):
        raise exception.InvalidParameterValue(
            _('extra_attributes must be a dictionary of attribute names to '
              'values'))
    attributes.update(extra_attributes)


def _parse_oidc_registration_status(value):
    """Decode iDRAC's JSON-encoded OIDC registration status attribute."""
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        status = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return status if isinstance(status, dict) else {}


def _check_oidc_registration_status(status, previous_sequence):
    """Classify an iDRAC OIDC registration status.

    :param status: the decoded RegistrationStatus attribute.
    :param previous_sequence: the status Sequence observed before the
        provider was configured, or None if there was none.
    :returns: a tuple of (result, error) where result is ``'success'``,
        ``'failed'`` or None while registration is still in progress, and
        error is a description of the failure.
    """
    # A status with the same sequence as before the PATCH predates this
    # configuration attempt.
    if (previous_sequence is not None
            and status.get('Sequence') == previous_sequence):
        return None, None

    request_status = str(status.get('Request Status') or '').lower()
    action = str(status.get('Action') or '').lower()
    if request_status == 'failed':
        error = (_('%(action)s failed: HTTP status %(status)s; %(error)s') %
                 {'action': action or 'registration',
                  'status': status.get('HTTP Status') or 'unknown',
                  'error': (status.get('HTTP Error')
                            or 'no error details returned')})
        return 'failed', error
    if (action == 'register' and request_status == 'success'
            and str(status.get('HTTP Status')) == '201'):
        return 'success', None
    return None, None


def _is_boot_order_flexibly_programmable(persistent, bios_settings):
    return persistent and 'SetBootOrderFqdd1' in bios_settings


def _flexibly_program_boot_order(device, drac_boot_mode):
    if device == boot_devices.DISK:
        if drac_boot_mode == 'Bios':
            bios_settings = {'SetBootOrderFqdd1': 'HardDisk.List.1-1'}
        else:
            # 'Uefi'
            bios_settings = {
                'SetBootOrderFqdd1': '*.*.*',  # Disks, which are all else
                'SetBootOrderFqdd2': 'NIC.*.*',
                'SetBootOrderFqdd3': 'Optical.*.*',
                'SetBootOrderFqdd4': 'Floppy.*.*',
            }
    elif device == boot_devices.PXE:
        bios_settings = {'SetBootOrderFqdd1': 'NIC.*.*'}
    else:
        # boot_devices.CDROM
        bios_settings = {'SetBootOrderFqdd1': 'Optical.*.*'}

    return bios_settings


class DracRedfishManagement(redfish_management.RedfishManagement):
    """iDRAC Redfish interface for management-related actions."""

    def _set_success(self, task):
        if task.node.clean_step:
            manager_utils.notify_conductor_resume_clean(task)
        elif task.node.service_step:
            manager_utils.notify_conductor_resume_service(task)
        else:
            manager_utils.notify_conductor_resume_deploy(task)

    def _set_failed(self, task, log_msg, error_msg):
        if task.node.clean_step:
            manager_utils.cleaning_error_handler(task, log_msg, error_msg)
        elif task.node.service_step:
            manager_utils.servicing_error_handler(task, log_msg, error_msg)
        else:
            manager_utils.deploying_error_handler(task, log_msg, error_msg)

    @METRICS.timer('DracRedfishManagement.clear_job_queue')
    @base.verify_step(priority=0)
    @base.clean_step(priority=0, requires_ramdisk=False)
    def clear_job_queue(self, task):
        """Clear iDRAC job queue.

        :param task: a TaskManager instance containing the node to act
                     on.
        :raises: RedfishError on an error.
        """
        try:
            drac_utils.execute_oem_manager_method(
                task, 'clear job queue',
                lambda m: m.job_service.delete_jobs(job_ids=['JID_CLEARALL']))
        except exception.RedfishError as exc:
            if "Oem/Dell/DellJobService is missing" in str(exc):
                LOG.warning('iDRAC on node %(node)s does not support '
                            'clearing Lifecycle Controller job queue '
                            'using the idrac-redfish driver. '
                            'If using iDRAC9, consider upgrading firmware.',
                            {'node': task.node.uuid})
            if task.node.provision_state != states.VERIFYING:
                raise

    @METRICS.timer('DracRedfishManagement.reset_idrac')
    @base.verify_step(priority=0)
    @base.clean_step(priority=0, requires_ramdisk=False)
    def reset_idrac(self, task):
        """Reset the iDRAC.

        :param task: a TaskManager instance containing the node to act
                     on.
        :raises: RedfishError on an error.
        """
        try:
            drac_utils.execute_oem_manager_method(
                task, 'reset iDRAC', lambda m: m.reset_idrac())
            redfish_utils.wait_until_get_system_ready(task.node)
            LOG.info('Reset iDRAC for node %(node)s done',
                     {'node': task.node.uuid})
        except exception.RedfishError as exc:
            if "Oem/Dell/DelliDRACCardService is missing" in str(exc):
                LOG.warning('iDRAC on node %(node)s does not support '
                            'iDRAC reset using the idrac-redfish driver. '
                            'If using iDRAC9, consider upgrading firmware. ',
                            {'node': task.node.uuid})
            if task.node.provision_state != states.VERIFYING:
                raise

    @METRICS.timer('DracRedfishManagement.known_good_state')
    @base.verify_step(priority=0)
    @base.clean_step(priority=0, requires_ramdisk=False)
    def known_good_state(self, task):
        """Reset iDRAC to known good state.

        An iDRAC is reset to a known good state by resetting it and
        clearing its job queue.

        :param task: a TaskManager instance containing the node to act
                     on.
        :raises: RedfishError on an error.
        """
        self.reset_idrac(task)
        self.clear_job_queue(task)
        LOG.info('Reset iDRAC to known good state for node %(node)s',
                 {'node': task.node.uuid})

    @METRICS.timer('DracRedfishManagement.add_client_trust_certificate')
    @base.clean_step(priority=0, argsinfo=_ADD_CLIENT_TRUST_ARGSINFO,
                     requires_ramdisk=False)
    @base.service_step(priority=0, abortable=False,
                       argsinfo=_ADD_CLIENT_TRUST_ARGSINFO,
                       requires_ramdisk=False)
    def add_client_trust_certificate(self, task, certificate):
        """Add outbound HTTPS trust while retaining all existing entries.

        This explicit step does not access OIDC configuration or other
        certificate types. Collection does not invoke it.
        """
        drac_utils.execute_oem_manager_method(
            task, 'add outbound HTTPS trust certificate',
            lambda manager: client_trust.add_certificate(
                manager.idrac_card_service, certificate, task.node.uuid))

    @METRICS.timer('DracRedfishManagement.set_ntp_servers')
    @base.clean_step(priority=0, argsinfo=_SET_NTP_ARGSINFO,
                     requires_ramdisk=False)
    @base.service_step(priority=0, abortable=False,
                       argsinfo=_SET_NTP_ARGSINFO, requires_ramdisk=False)
    def set_ntp_servers(self, task, ntp_servers, enable_ntp=True,
                        timezone=None, extra_attributes=None):
        """Program the iDRAC NTP server settings.

        This is an out-of-band service step, invocable from a runbook, that
        PATCHes the Dell OEM iDRAC attributes directly. No database changes
        are made and the settings apply immediately on the iDRAC.

        :param task: a TaskManager instance containing the node to act on.
        :param ntp_servers: a list of NTP server addresses (up to three are
            used by the iDRAC).
        :param enable_ntp: whether to enable NTP synchronisation. Default
            True.
        :param timezone: optional iDRAC timezone string.
        :param extra_attributes: optional dict of raw Dell OEM attributes
            merged into the PATCH.
        :raises: InvalidParameterValue if ntp_servers is invalid.
        :raises: RedfishError on an error talking to the BMC.
        """
        _validate_server_list('ntp_servers', ntp_servers,
                              _MAX_NTP_SERVERS, enable_ntp)

        attributes = {'NTPConfigGroup.1.NTPEnable': _bool_to_idrac(enable_ntp)}
        for index in range(_MAX_NTP_SERVERS):
            value = ntp_servers[index] if index < len(ntp_servers) else ''
            attributes['NTPConfigGroup.1.NTP%d' % (index + 1)] = value

        if timezone:
            attributes['Time.1.Timezone'] = timezone

        _merge_extra_attributes(attributes, extra_attributes)

        drac_utils.set_dell_attributes(task, attributes, target='iDRAC')
        LOG.info('Set NTP servers for node %(node)s', {'node': task.node.uuid})

    @METRICS.timer('DracRedfishManagement.set_dns_servers')
    @base.clean_step(priority=0, argsinfo=_SET_DNS_ARGSINFO,
                     requires_ramdisk=False)
    @base.service_step(priority=0, abortable=False,
                       argsinfo=_SET_DNS_ARGSINFO, requires_ramdisk=False)
    def set_dns_servers(self, task, dns_servers, dns_domain_name=None,
                        extra_attributes=None):
        """Program the iDRAC DNS server settings.

        This is an out-of-band service step, invocable from a runbook, that
        PATCHes the Dell OEM iDRAC attributes directly. It configures the
        static IPv4 DNS servers and always disables learning the DNS servers
        and domain name from DHCP so the static values take effect.

        :param task: a TaskManager instance containing the node to act on.
        :param dns_servers: a list of DNS server addresses (up to two static
            IPv4 servers are used by the iDRAC).
        :param dns_domain_name: optional DNS domain name to set.
        :param extra_attributes: optional dict of raw Dell OEM attributes
            merged into the PATCH.
        :raises: InvalidParameterValue if dns_servers is invalid.
        :raises: RedfishError on an error talking to the BMC.
        """
        _validate_server_list('dns_servers', dns_servers,
                              _MAX_DNS_SERVERS, True)

        # Static DNS settings only take effect when the iDRAC is not told to
        # learn them from DHCP. iDRAC exposes duplicate DHCP flags for both
        # the servers and the domain name, so disable all of them.
        attributes = {
            'IPv4.1.DNSFromDHCP': 'Disabled',
            'IPv4Static.1.DNSFromDHCP': 'Disabled',
            'NIC.1.DNSDomainFromDHCP': 'Disabled',
            'NIC.1.DNSDomainNameFromDHCP': 'Disabled',
        }
        for index in range(_MAX_DNS_SERVERS):
            value = dns_servers[index] if index < len(dns_servers) else ''
            attributes['IPv4Static.1.DNS%d' % (index + 1)] = value

        if dns_domain_name is not None:
            attributes['NIC.1.DNSDomainName'] = dns_domain_name

        _merge_extra_attributes(attributes, extra_attributes)

        drac_utils.set_dell_attributes(task, attributes, target='iDRAC')
        LOG.info('Set DNS servers for node %(node)s', {'node': task.node.uuid})

    # Runbooks and node step state store step arguments, so production
    # runbooks should omit initial_access_token and use the secret config
    # option instead.
    @METRICS.timer('DracRedfishManagement.set_oidc_config')
    @base.clean_step(priority=0, abortable=True,
                     argsinfo=_SET_OIDC_ARGSINFO, requires_ramdisk=False)
    @base.service_step(priority=0, abortable=True,
                       argsinfo=_SET_OIDC_ARGSINFO, requires_ramdisk=False)
    def set_oidc_config(self, task, discovery_url=None,
                        initial_access_token=None, https_certificate=None,
                        name='SSO', enable_oidc=True, provider_index=1,
                        registration_timeout=600, extra_attributes=None):
        """Program the iDRAC OpenID Connect (SSO) settings.

        This is an out-of-band service step, invocable from a runbook, that
        PATCHes the Dell OEM iDRAC attributes directly to configure an
        OpenID Connect provider for single sign-on. When enabling a provider,
        iDRAC uses the initial access token to dynamically register an RFC
        7591 client. Registration takes minutes, so the step is asynchronous:
        it returns a wait state and a periodic task completes it once iDRAC
        reports the outcome. Omit the provider values from the step to use
        the corresponding [drac] OIDC config options.

        :param task: a TaskManager instance containing the node to act on.
        :param discovery_url: the provider discovery URL.
        :param initial_access_token: initial access token for dynamic client
            registration.
        :param https_certificate: PEM-encoded CA certificate used to validate
            the provider.
        :param name: a display name for the provider entry.
        :param enable_oidc: whether to enable the provider. Default True.
        :param provider_index: which OpenIDConnectServer slot to program
            (1-based). Default 1.
        :param registration_timeout: seconds to wait for dynamic client
            registration to complete. Default 600.
        :param extra_attributes: optional dict of raw Dell OEM attributes
            merged into the PATCH.
        :raises: InvalidParameterValue if an argument is invalid.
        :raises: RedfishError on an error talking to the BMC.
        :returns: states.CLEANWAIT or states.SERVICEWAIT while registration
            is pending when enabling a provider, otherwise None.
        """
        if (not isinstance(provider_index, int)
                or isinstance(provider_index, bool)
                or not 1 <= provider_index <= _MAX_OIDC_PROVIDERS):
            raise exception.InvalidParameterValue(
                _('provider_index must be an integer from 1 to %(maximum)d') %
                {'maximum': _MAX_OIDC_PROVIDERS})
        if (not isinstance(registration_timeout, (int, float))
                or isinstance(registration_timeout, bool)
                or registration_timeout <= 0):
            raise exception.InvalidParameterValue(
                _('registration_timeout must be a positive number'))
        if enable_oidc:
            if discovery_url is None:
                discovery_url = CONF.drac.oidc_discovery_url
            if initial_access_token is None:
                initial_access_token = CONF.drac.oidc_initial_access_token
            if https_certificate is None:
                https_certificate = _read_oidc_https_certificate_file()
            if (not isinstance(discovery_url, str)
                    or not discovery_url.startswith('https://')):
                raise exception.InvalidParameterValue(
                    _('discovery_url must be an HTTPS URL'))
            if (not isinstance(initial_access_token, str)
                    or not initial_access_token.strip()):
                raise exception.InvalidParameterValue(
                    _('initial_access_token must be a non-empty string'))
            if isinstance(https_certificate, str) and \
                    not https_certificate.strip():
                https_certificate = None
            if https_certificate is not None and (
                    not isinstance(https_certificate, str)
                    or '-----BEGIN CERTIFICATE-----' not in https_certificate
                    or '-----END CERTIFICATE-----' not in https_certificate):
                raise exception.InvalidParameterValue(
                    _('https_certificate must contain a PEM certificate'))

        prefix = 'OpenIDConnectServer.%d.' % provider_index
        status_attribute = prefix + 'RegistrationStatus'
        attributes = {prefix + 'Enabled': '1' if enable_oidc else '0'}
        if enable_oidc:
            attributes.update({
                prefix + 'Name': name,
                prefix + 'DiscoveryURL': discovery_url,
                prefix + 'RegistrationDetails':
                    'bearer ' + initial_access_token,
            })
            if https_certificate is not None:
                attributes[prefix + 'HttpsCertificate'] = https_certificate
        _merge_extra_attributes(attributes, extra_attributes)

        previous_status = {}
        if enable_oidc:
            current = drac_utils.get_dell_attributes(task, target='System')
            previous_status = _parse_oidc_registration_status(
                current.get(status_attribute))

        drac_utils.set_dell_attributes(task, attributes, target='System')

        if not enable_oidc:
            LOG.info('Disabled OIDC provider %(index)d for node %(node)s',
                     {'index': provider_index, 'node': task.node.uuid})
            return

        node = task.node
        node.set_driver_internal_info(_OIDC_REGISTRATION_INFO, {
            'provider_index': provider_index,
            'previous_sequence': previous_status.get('Sequence'),
            'deadline': time.time() + registration_timeout,
        })
        deploy_utils.set_async_step_flags(node, skip_current_step=True,
                                          polling=True)
        LOG.info('Configured OIDC provider %(index)d for node %(node)s; '
                 'waiting for iDRAC to register with the provider',
                 {'index': provider_index, 'node': node.uuid})
        return deploy_utils.get_async_step_return_state(node)

    @METRICS.timer('DracRedfishManagement._query_oidc_registration_status')
    @periodics.node_periodic(
        purpose='checking iDRAC OIDC dynamic client registration',
        spacing=CONF.drac.query_oidc_registration_status_interval,
        filters={'reserved': False, 'maintenance': False,
                 'provision_state_in': {states.CLEANWAIT,
                                        states.SERVICEWAIT}},
        predicate_extra_fields=['driver_internal_info'],
        predicate=lambda n: (
            n.driver_internal_info.get(_OIDC_REGISTRATION_INFO)
        ),
    )
    def _query_oidc_registration_status(self, task, manager, context):
        """Periodic job to check iDRAC OIDC registration."""
        self._check_oidc_registration(task)

    @METRICS.timer('DracRedfishManagement._clear_oidc_registration_aborted')
    @periodics.node_periodic(
        purpose='cleaning up aborted iDRAC OIDC dynamic client registration',
        spacing=CONF.drac.query_oidc_registration_status_interval,
        filters={'reserved': False,
                 'provision_state_in': {states.CLEANFAIL,
                                        states.SERVICEFAIL}},
        predicate_extra_fields=['driver_internal_info'],
        predicate=lambda n: (
            n.driver_internal_info.get(_OIDC_REGISTRATION_INFO)
        ),
    )
    def _clear_oidc_registration_aborted(self, task, manager, context):
        """Periodic job to discard the state of an aborted registration.

        Aborting the set_oidc_config step leaves its registration state in
        driver_internal_info, and nothing is waiting on it any more.
        """
        task.upgrade_lock()
        task.node.del_driver_internal_info(_OIDC_REGISTRATION_INFO)
        task.node.save()

    def _check_oidc_registration(self, task):
        """Check the progress of an iDRAC OIDC dynamic registration."""
        node = task.node
        info = node.driver_internal_info.get(_OIDC_REGISTRATION_INFO)
        current_step = node.clean_step or node.service_step or {}
        if current_step.get('step') != 'set_oidc_config':
            # Left over from an earlier operation; nothing is waiting on it.
            task.upgrade_lock()
            task.node.del_driver_internal_info(_OIDC_REGISTRATION_INFO)
            task.node.save()
            return

        provider_index = info['provider_index']
        status_attribute = ('OpenIDConnectServer.%d.RegistrationStatus'
                            % provider_index)
        timed_out = time.time() >= info['deadline']
        try:
            current = drac_utils.get_dell_attributes(task, target='System')
        except exception.RedfishError as e:
            if not timed_out:
                LOG.warning('Unable to read OIDC registration status for '
                            'node %(node)s, will retry: %(error)s',
                            {'node': node.uuid, 'error': e})
                return
            result, error = 'failed', str(e)
        else:
            status = _parse_oidc_registration_status(
                current.get(status_attribute))
            LOG.debug('iDRAC OIDC registration status for node %(node)s '
                      'provider %(index)d: %(status)s',
                      {'node': node.uuid, 'index': provider_index,
                       'status': status})
            result, error = _check_oidc_registration_status(
                status, info.get('previous_sequence'))
            if result is None:
                if not timed_out:
                    return
                result = 'failed'
                error = _('timed out waiting for registration to complete')

        # upgrade_lock() reloads task.node, so use the new object from here.
        task.upgrade_lock()
        node = task.node
        node.del_driver_internal_info(_OIDC_REGISTRATION_INFO)
        node.save()
        if result == 'success':
            LOG.info('iDRAC registered OIDC provider %(index)d for node '
                     '%(node)s', {'index': provider_index, 'node': node.uuid})
            self._set_success(task)
        else:
            error_msg = (_('iDRAC OIDC provider %(index)d registration '
                           'failed for node %(node)s: %(error)s') %
                         {'index': provider_index, 'node': node.uuid,
                          'error': error})
            self._set_failed(task, error_msg, error_msg)

    # Runbooks and node step state store step arguments.  Production
    # runbooks should omit username and rely on [drac]snmpv3_username or
    # the service-tag derivation; passphrases are never accepted as step
    # arguments and are derived from the dedicated secret master key.
    @METRICS.timer('DracRedfishManagement.configure_snmpv3_user')
    @base.clean_step(priority=0, abortable=False,
                     argsinfo=_CONFIGURE_SNMPV3_USER_ARGSINFO,
                     requires_ramdisk=False)
    @base.service_step(priority=0, abortable=False,
                       argsinfo=_CONFIGURE_SNMPV3_USER_ARGSINFO,
                       requires_ramdisk=False)
    def configure_snmpv3_user(self, task, username=None, slot=3,
                              auth_protocol='SHA', privacy_protocol='AES',
                              extra_attributes=None):
        """Configure an SNMPv3 credential on the iDRAC for SNMP polling.

        This is an out-of-band clean and service step, invocable from a
        runbook, that PATCHes the Dell OEM iDRAC attributes to provision a
        local user slot whose sole purpose is SNMPv3 polling by an external
        monitoring system.

        SNMPv3 requires a local credential independently of any authentication
        configured for interactive or API access.

        The account has Login privilege only and no IPMI LAN or Serial
        access. Its local login password is randomly generated on each run;
        monitoring uses the separate SNMPv3 passphrases.

        Passphrases are derived from [drac]snmpv3_master_key and the node's
        Dell service tag using the versioned ironic.common.snmpv3 helper. The
        service tag is read from the inspection inventory serial number
        (``inventory.system_vendor.serial_number``); it is the single source
        of the service tag. Secrets never enter step arguments or node state.
        A valid service tag is required even if an explicit username is
        supplied.

        :param task: a TaskManager instance containing the node to act on.
        :param username: iDRAC local account username. If omitted,
            [drac]snmpv3_username is used; if that is also unset, the name is
            derived from the node's Dell service tag as
            ``"<prefix>-<lowercase service tag>"`` where the prefix comes from
            [drac]snmpv3_username_prefix (default ``"uc"``).
        :param slot: iDRAC user slot to program (3-5). Slots 1 and 2 are
            reserved (slot 2 holds the factory root account on iDRAC9) and
            slots 6-16 belong to configure_tenant_user. Default 3.
        :param auth_protocol: SNMPv3 authentication protocol
            (SHA, MD5, None, SHA-384, SHA-512). Default ``"SHA"``.
        :param privacy_protocol: SNMPv3 privacy protocol
            (AES, DES, None, AES-256). Default ``"AES"``.
        :param extra_attributes: optional dict of raw Dell OEM attribute
            name/value pairs merged into the PATCH. Users.* keys are rejected.
        :raises: InvalidParameterValue on invalid arguments or missing
            master key or service tag.
        :raises: RedfishError on an error talking to the BMC.
        """
        # --- validate slot ---
        _validate_snmpv3_slot(slot)

        # --- validate protocol choices ---
        if auth_protocol not in _SNMPV3_AUTH_PROTOCOLS:
            raise exception.InvalidParameterValue(
                _('auth_protocol must be one of: %(choices)s')
                % {'choices': ', '.join(_SNMPV3_AUTH_PROTOCOLS)})
        if privacy_protocol not in _SNMPV3_PRIVACY_PROTOCOLS:
            raise exception.InvalidParameterValue(
                _('privacy_protocol must be one of: %(choices)s')
                % {'choices': ', '.join(_SNMPV3_PRIVACY_PROTOCOLS)})

        if auth_protocol == 'None' and privacy_protocol != 'None':
            raise exception.InvalidParameterValue(
                _('SNMPv3 privacy requires an authentication protocol'))

        # Dell inspection records the service tag as the inventory serial.
        # A present-but-partial inventory must surface as a clean
        # InvalidParameterValue rather than a raw KeyError/TypeError.
        inspection = inspect_utils.get_inspection_data(task.node, task.context)
        inventory = inspection.get('inventory') or {}
        system_vendor = inventory.get('system_vendor') or {}
        service_tag = system_vendor.get('serial_number')
        if not service_tag:
            raise exception.InvalidParameterValue(
                _('Inspection inventory for the node does not contain a Dell '
                  'service tag (system_vendor.serial_number); run inspection '
                  'before this step'))
        try:
            credentials = snmpv3.derive_credentials(
                CONF.drac.snmpv3_master_key, service_tag,
                prefix=CONF.drac.snmpv3_username_prefix)
        except ValueError as exc:
            raise exception.InvalidParameterValue(str(exc)) from None

        if username is None:
            username = CONF.drac.snmpv3_username
        username = username or credentials['username']
        auth_passphrase = credentials['auth_passphrase']
        privacy_passphrase = credentials['privacy_passphrase']

        prefix = 'Users.%d.' % slot
        attributes = {
            prefix + 'Enable': 'Enabled',
            # Bit 0 grants Login only, not administrative privileges.
            prefix + 'Privilege': 1,
            prefix + 'IpmiLanPrivilege': 'No Access',
            prefix + 'IpmiSerialPrivilege': 'No Access',
            prefix + 'SolEnable': 'Disabled',
            prefix + 'ProtocolEnable': 'Enabled',
            prefix + 'AuthenticationProtocol': auth_protocol,
            prefix + 'PrivacyProtocol': privacy_protocol,
            prefix + 'SNMPv3AuthenticationPassphrase': auth_passphrase,
            prefix + 'SNMPv3PrivacyPassphrase': privacy_passphrase,
        }
        # Do not allow secrets or account settings to enter persisted step
        # arguments through extra_attributes or bypass the activation order.
        if extra_attributes:
            if not isinstance(extra_attributes, dict):
                raise exception.InvalidParameterValue(
                    _('extra_attributes must be a dictionary'))
            if any(key.startswith('Users.') for key in extra_attributes):
                raise exception.InvalidParameterValue(
                    _('User attributes cannot be supplied in '
                      'extra_attributes'))
        _merge_extra_attributes(attributes, extra_attributes)

        LOG.debug('Configuring SNMPv3 user slot %(slot)d (%(username)s) '
                  'for node %(node)s',
                  {'slot': slot, 'username': username,
                   'node': task.node.uuid})

        # A failed reconfiguration must not leave an older protocol handoff.
        _set_snmpv3_extra(task, None)
        _configure_user(task, slot, username, _generate_login_password(),
                        attributes)
        # Enable separate passphrases only after both have been configured.
        drac_utils.set_dell_attributes(task, {
            prefix + 'EnableSNMPv3Passphrase': 'Enabled',
        }, target='iDRAC')

        # Persist only observed, non-secret settings for monitoring clients.
        applied_auth, applied_privacy = _read_snmpv3_user(
            task, prefix, username)
        if (applied_auth, applied_privacy) != (auth_protocol,
                                               privacy_protocol):
            LOG.warning('BMC applied SNMPv3 protocols %(applied)s differ '
                        'from requested %(requested)s for node %(node)s',
                        {'applied': (applied_auth, applied_privacy),
                         'requested': (auth_protocol, privacy_protocol),
                         'node': task.node.uuid})
        _set_snmpv3_extra(task, {
            'username': username,
            'auth_protocol': applied_auth,
            'privacy_protocol': applied_privacy,
        })

        LOG.info('Configured SNMPv3 user slot %(slot)d (%(username)s) '
                 'for node %(node)s',
                 {'slot': slot, 'username': username,
                  'node': task.node.uuid})

    @METRICS.timer('DracRedfishManagement.configure_tenant_user')
    @base.deploy_step(priority=0, abortable=False,
                      argsinfo=_CONFIGURE_TENANT_USER_ARGSINFO)
    @base.clean_step(priority=0, abortable=False,
                     argsinfo=_CONFIGURE_TENANT_USER_ARGSINFO,
                     requires_ramdisk=False)
    @base.service_step(priority=0, abortable=False,
                       argsinfo=_CONFIGURE_TENANT_USER_ARGSINFO,
                       requires_ramdisk=False)
    def configure_tenant_user(self, task, role_name, privileges,
                              oem_privileges):
        """Configure the node's project tenant account on iDRAC9 or iDRAC10.

        The username and password are derived from [drac]tenant_master_key_file
        and the node's lessee project using ironic.common.tenant_user. A node
        without a lessee fails before any BMC writes. Accounts of other
        projects and duplicate accounts in slots 6-16 are removed, so each
        node holds at most one tenant account. Repeating the step reapplies
        the credentials and replaces the role's permissions on iDRAC10 or
        the user's privilege bitmask on iDRAC9. IPMI, SOL and SNMP access
        are disabled for the account. Slots 1-5 are never modified; a full
        tenant range fails before writes.

        :param task: a TaskManager instance containing the node to act on.
        :param role_name: custom role name on iDRAC10; unused on iDRAC9.
        :param privileges: list of standard Redfish role privileges.
        :param oem_privileges: list of Dell OEM role privileges.
        """
        _validate_tenant_args(role_name, privileges, oem_privileges)
        node = task.node
        _discard_tenant_task(node)
        credentials = _derive_tenant_credentials(node)
        username = credentials['username']
        current = drac_utils.get_dell_attributes(task, target='iDRAC')
        # Work out the grant before any BMC writes.
        if _exposes_user_attribute(current, 'Role'):
            grant = ('Role', role_name)
        elif _exposes_user_attribute(current, 'Privilege'):
            grant = ('Privilege', _idrac9_user_privilege(
                privileges, oem_privileges))
        else:
            raise exception.RedfishError(
                error=_('Tenant account exposes neither Role nor Privilege '
                        'in Dell attributes'))
        # Keep only this project's first account with no unfinished removal.
        # Reset every other tenant slot, then configure with fresh attributes.
        pending = node.driver_internal_info.get(_TENANT_REMOVAL_PENDING, [])
        tenant_slots = _tenant_slots(node, current)
        own = next((slot for slot in tenant_slots
                    if slot not in pending and _same_attribute(
                        username, current['Users.%d.UserName' % slot])),
                   None)
        stale = [slot for slot in tenant_slots if slot != own]
        if _remove_tenant_accounts(task, stale, current):
            return self._wait_for_tenant_removal(task)
        if stale:
            # Removed synchronously; select from the reset slots.
            current = drac_utils.get_dell_attributes(task, target='iDRAC')
        slot = _select_tenant_slot(current, username)
        prefix = 'Users.%d.' % slot
        attributes = _tenant_base_attributes(prefix)
        attributes[prefix + grant[0]] = grant[1]
        if grant[0] == 'Role':
            _configure_tenant_role(task, role_name, privileges, oem_privileges)
        _configure_user(task, slot, username, credentials['password'],
                        attributes)
        applied = drac_utils.get_dell_attributes(task, target='iDRAC')
        expected = {prefix + 'UserName': username, **attributes}
        if any(not _same_attribute(value, applied.get(key))
               for key, value in expected.items()):
            raise exception.RedfishError(
                error=_('Tenant account settings do not match readback'))
        LOG.info('Configured tenant user %(username)s in slot %(slot)d for '
                 'node %(node)s',
                 {'username': username, 'slot': slot, 'node': node.uuid})

    def get_clean_steps(self, task):
        """Enable tenant removal in automated cleaning when configured.

        [conductor]clean_step_priority_override still takes precedence.
        """
        steps = super().get_clean_steps(task)
        if not CONF.drac.tenant_master_key_file:
            return steps
        return [dict(step, priority=_REMOVE_TENANT_USERS_PRIORITY)
                if step['step'] == 'remove_tenant_users' else step
                for step in steps]

    @METRICS.timer('DracRedfishManagement.remove_tenant_users')
    @base.clean_step(priority=0, abortable=False, requires_ramdisk=False)
    @base.service_step(priority=0, abortable=False, requires_ramdisk=False)
    def remove_tenant_users(self, task):
        """Remove every derived tenant account from slots 6-16.

        Runs in automated cleaning when [drac]tenant_master_key_file is
        set, so a node never keeps a previous tenant's account. Only
        accounts with the derived ``t-`` username shape are removed; slots
        1-5 and other accounts are kept.

        :param task: a TaskManager instance containing the node to act on.
        """
        _discard_tenant_task(task.node)
        current = drac_utils.get_dell_attributes(task, target='iDRAC')
        slots = _tenant_slots(task.node, current)
        if _remove_tenant_accounts(task, slots, current):
            return self._wait_for_tenant_removal(task)
        if slots:
            LOG.info('Removed tenant user slots %(slots)s for node %(node)s',
                     {'slots': slots, 'node': task.node.uuid})
        else:
            LOG.info('No tenant user accounts to remove for node %s',
                     task.node.uuid)

    def _wait_for_tenant_removal(self, task):
        node = task.node
        # Every wait gets the full timeout, including a retry that follows
        # an import still running from an earlier attempt.
        node.set_driver_internal_info(_TENANT_REMOVAL_TASK, dict(
            node.driver_internal_info[_TENANT_REMOVAL_TASK],
            deadline=time.time() + CONF.drac.tenant_reset_timeout))
        # Both steps run again after the reset and rescan slots 6-16: the
        # import may have been started by the other step for other slots.
        deploy_utils.set_async_step_flags(
            node, skip_current_step=False, polling=True)
        node.save()
        return deploy_utils.get_async_step_return_state(node)

    @METRICS.timer('DracRedfishManagement._query_tenant_removal_status')
    @periodics.node_periodic(
        purpose='checking tenant account reset imports',
        spacing=CONF.drac.query_tenant_reset_status_interval,
        filters={'reserved': False, 'maintenance': False,
                 'provision_state_in': _TENANT_WAIT_STATES},
        predicate_extra_fields=['driver_internal_info'],
        predicate=lambda n: n.driver_internal_info.get(_TENANT_REMOVAL_TASK),
    )
    def _query_tenant_removal_status(self, task, manager, context):
        """Resume tenant steps after the persisted SCP import completes."""
        self._check_tenant_removal(task)

    def _check_tenant_removal(self, task):
        node = task.node
        info = _waiting_tenant_reset(node)
        if not info:
            return
        timed_out = time.time() >= info['deadline']
        try:
            monitor = redfish_utils.get_task_monitor(node, info['uri'])
        except (exception.RedfishError, sushy.exceptions.SushyError,
                ValueError, AttributeError) as exc:
            # The task may be gone (HTTP 404) or unreadable (HTTP 400 after
            # a failed import, or a malformed body). The Dell job decides.
            job = _finished_reset_job(task, info['uri'])
            if job is None or (job is not _RESET_JOB_GONE
                               and job['JobState'] == 'Running'):
                # The import may still be running, so keep following it.
                if timed_out:
                    self._fail_tenant_removal(task, info, exc)
                else:
                    LOG.warning('Unable to poll tenant account reset for '
                                'node %(node)s, will retry: %(error)s',
                                {'node': node.uuid, 'error': exc})
                return
            if (job is not _RESET_JOB_GONE
                    and job['JobState'] != 'Completed'):
                self._fail_tenant_removal(
                    task, info, exception.RedfishError(
                        error=_('Tenant account reset job %(job)s '
                                '%(state)s: %(message_id)s %(message)s')
                        % {'job': job.get('Id'), 'state': job['JobState'],
                           'message_id': job.get('MessageId'),
                           'message': job.get('Message')}))
                return
            # The job completed or is gone; the readback decides.
            monitor = None
        else:
            if monitor.is_processing:
                if timed_out:
                    self._fail_tenant_removal(
                        task, info, exception.RedfishError(
                            error=_('Tenant account reset import did not '
                                    'complete within %d seconds')
                            % CONF.drac.tenant_reset_timeout))
                return
        if not self._lock_tenant_reset(task, info):
            return
        try:
            if monitor is not None:
                _check_reset_task(monitor)
            _verify_tenant_account_reset(task, info['slots'])
        except Exception as exc:
            # Any error here fails the step: the node is in a wait state and
            # would otherwise be polled until the callback timeout.
            if not isinstance(exc, (exception.RedfishError,
                                    sushy.exceptions.SushyError)):
                LOG.exception('Unexpected error checking the tenant account '
                              'reset of node %s', task.node.uuid)
            self._fail_tenant_removal(task, info, exc)
            return
        node = task.node
        node.del_driver_internal_info(_TENANT_REMOVAL_TASK)
        node.del_driver_internal_info(_TENANT_REMOVAL_LAST_IMPORT)
        # Keep slots this import did not cover, for example when it was an
        # earlier import that the step followed. The step runs again and
        # resets them.
        uncovered = [slot for slot in node.driver_internal_info.get(
                         _TENANT_REMOVAL_PENDING, [])
                     if slot not in info['slots']]
        if uncovered:
            node.set_driver_internal_info(_TENANT_REMOVAL_PENDING, uncovered)
        else:
            node.del_driver_internal_info(_TENANT_REMOVAL_PENDING)
        node.save()
        LOG.info('Reset tenant user slots %(slots)s for node %(node)s',
                 {'slots': info['slots'], 'node': node.uuid})
        self._set_success(task)

    def _lock_tenant_reset(self, task, info):
        """Take the exclusive lock, unless the node moved on while polling."""
        # upgrade_lock() reloads task.node, so callers must re-read it.
        task.upgrade_lock()
        node = task.node
        if (node.provision_state in _TENANT_WAIT_STATES
                and _waiting_tenant_reset(node) == info):
            return True
        LOG.debug('Tenant account reset for node %s changed while polling, '
                  'skipping', node.uuid)
        return False

    def _fail_tenant_removal(self, task, info, exc):
        """Fail the step, keeping what a retry needs.

        The pending slots and the last import stay: a retry follows the
        import if the job queue still reports it unfinished, and submits a
        fresh one otherwise. clear_job_queue ends a stuck import.
        """
        if not self._lock_tenant_reset(task, info):
            return
        node = task.node
        error = str(exc)
        node.del_driver_internal_info(_TENANT_REMOVAL_TASK)
        node.save()
        self._set_failed(task, 'Tenant account reset failed for node '
                         '%s: %s' % (node.uuid, error), error)
