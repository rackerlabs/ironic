============
iDRAC driver
============

Overview
========

The integrated Dell Remote Access Controller (iDRAC_) is an out-of-band
management platform on Dell EMC servers, and is supported directly by
the ``idrac`` hardware type. This driver utilizes the Distributed
Management Task Force (DMTF) Redfish protocol to perform all of it's
functions. In older versions of Ironic, this driver leveraged
Web Services for Management (WSMAN) protocol.

iDRAC_ hardware is also supported by the generic ``ipmi`` and ``redfish``
hardware types, though with smaller feature sets.

Key features of the Dell iDRAC driver include:

* Out-of-band node inspection
* Boot device management and firmware management
* Power management
* RAID controller management and RAID volume configuration
* BIOS settings configuration

Ironic Features
---------------

The ``idrac`` hardware type extends the ``redfish`` hardware type
and supports the following Ironic interfaces:

* `BIOS Interface`_: BIOS management
* `Inspect Interface`_: Hardware inspection
* `Management Interface`_: Boot device and firmware management
* Power Interface: Power management
* `RAID Interface`_: RAID controller and disk management
* `Vendor Interface`_: eject virtual media (Redfish)

Prerequisites
-------------

The ``idrac`` hardware type requires the ``sushy`` library and the vendor extensions
to be installed on the ironic conductor node(s) if an Ironic node is
configured to use an ``idrac-redfish`` interface implementation, for example::

   sudo pip install 'sushy>=5.6.0'

Enabling
--------

The iDRAC driver supports Redfish for the bios, inspect, management, power,
and raid interfaces.

The ``idrac-redfish`` implementation must be enabled
to use Redfish for an interface.

To enable the ``idrac`` hardware type, add the following to your
``/etc/ironic/ironic.conf``:

.. code-block:: ini

    [DEFAULT]
    enabled_hardware_types=idrac
    enabled_management_interfaces=idrac-redfish
    enabled_power_interfaces=redfish

To enable all optional features (BIOS, inspection, RAID, and vendor passthru),
use the following configuration:

.. code-block:: ini

    [DEFAULT]
    enabled_hardware_types=idrac
    enabled_bios_interfaces=redfish
    enabled_firmware_interfaces=redfish
    enabled_inspect_interfaces=idrac-redfish
    enabled_management_interfaces=idrac-redfish
    enabled_power_interfaces=idrac-redfish
    enabled_raid_interfaces=idrac-redfish
    enabled_vendor_interfaces=idrac-redfish

Below is the list of supported interface implementations in priority
order:

================     ===================================================
Interface            Supported Implementations
================     ===================================================
``bios``             ``idrac-redfish``, ``no-bios``
``boot``             ``ipxe``, ``pxe``, ``http-ipxe``, ``http``,
                     ``redfish-https``, ``idrac-redfish-virtual-media``
``console``          ``no-console``
``deploy``           ``direct``, ``ansible``, ``ramdisk``
``firmware``         ``redfish``, ``no-firmware``
``inspect``          ``idrac-redfish``,
                     ``agent``, ``no-inspect``
``management``       ``idrac-redfish``
``network``          ``flat``, ``neutron``, ``noop``
``power``            ``redfish``, ``idrac-redfish``
``raid``             ``idrac-redfish``, ``no-raid``
``rescue``           ``no-rescue``, ``agent``
``storage``          ``noop``, ``cinder``, ``external``
``vendor``           ``redfish``, ``idrac-redfish``,
                     ``no-vendor``
================     ===================================================

Protocol-specific Properties
----------------------------

The Redfish protocols require different properties to be specified
in the Ironic node's ``driver_info`` field to communicate with the bare
metal system's iDRAC.

The Redfish protocol requires the following properties:

* ``redfish_username``: The Redfish user name to use when
  communicating with the iDRAC. Usually ``root``.
* ``redfish_password``: The password for the Redfish user to use
  when communicating with the iDRAC.
* ``redfish_address``: The URL address of the iDRAC. It must include the
  authority portion of the URL, and can optionally include the scheme. If
  the scheme is missing, https is assumed.
* ``redfish_system_id``: The Redfish ID of the server to be
  managed. This should always be: ``/redfish/v1/Systems/System.Embedded.1``.

For other Redfish protocol parameters see :doc:`/admin/drivers/redfish`.

Enrolling
---------

The following command enrolls a bare metal node with the ``idrac``
hardware type using Redfish for all interfaces:

.. code-block:: bash

    openstack baremetal node create --driver idrac \
        --driver-info redfish_username=user \
        --driver-info redfish_password=pa$$w0rd \
        --driver-info redfish_address=drac.host \
        --driver-info redfish_system_id=/redfish/v1/Systems/System.Embedded.1 \
        --bios-interface redfish \
        --inspect-interface idrac-redfish \
        --management-interface idrac-redfish \
        --power-interface redfish \
        --raid-interface idrac-redfish \
        --vendor-interface redfish

BIOS Interface
==============

The BIOS interface implementations supported by the ``idrac`` hardware type
allows BIOS to be configured with the standard clean/deploy step approach.

Example
-------
A clean step to enable ``Virtualization`` and ``SRIOV`` in BIOS of an iDRAC
BMC would be as follows::

  {
    "target":"clean",
    "clean_steps": [
      {
        "interface": "bios",
        "step": "apply_configuration",
        "args": {
          "settings": [
            {
              "name": "ProcVirtualization",
              "value": "Enabled"
            },
            {
              "name": "SriovGlobalEnable",
              "value": "Enabled"
            }
          ]
        }
      }
    ]
  }

See the `Known Issues`_ for a known issue with ``factory_reset`` clean step.
For additional details of BIOS configuration, see :doc:`/admin/bios`.

Inspect Interface
=================

The Dell iDRAC out-of-band inspection process catalogs all the same
attributes of the server as the IPMI driver. Unlike IPMI, it does this
without requiring the system to be rebooted, or even to be powered on.
Inspection is performed using the Redfish protocol directly
without affecting the operation of the system being inspected.

The inspection discovers the following properties:

* ``cpu_arch``: cpu architecture
* ``local_gb``: disk size in gigabytes
* ``memory_mb``: memory size in megabytes

Extra capabilities:

* ``boot_mode``: UEFI or BIOS boot mode.
* ``pci_gpu_devices``: number of GPU devices connected to the bare metal.

It also creates baremetal ports for each NIC port detected in the system.
The ``idrac-redfish`` inspect interface does not currently set ``pxe_enabled``
on the ports. The user should ensure that ``pxe_enabled`` is set correctly on
the ports following inspection with the ``idrac-redfish`` inspect interface.

Management Interface
====================

The management interface for ``idrac-redfish`` supports:

* updating firmware on nodes using a manual cleaning step. See
  :doc:`/admin/drivers/redfish` for more information on firmware update
  support.

BMC configuration service steps
-------------------------------

The ``idrac-redfish`` management interface provides out-of-band cleaning and
service steps for programming common iDRAC settings. They PATCH the Dell OEM
``DellAttributes`` resources directly over Redfish (the iDRAC attributes for
NTP and DNS, the System attributes for OpenID Connect) and apply immediately
without a reboot. They can be run individually or bundled into a runbook:

* ``set_ntp_servers`` -- configure NTP servers (up to three) and,
  optionally, the timezone. Arguments: ``ntp_servers`` (required list),
  ``enable_ntp`` (default ``true``), ``timezone``.
* ``set_dns_servers`` -- configure the static IPv4 DNS servers (up to two)
  and, optionally, the DNS domain name. Learning the DNS servers and domain
  name from DHCP is always disabled. Arguments: ``dns_servers`` (required
  list), ``dns_domain_name``.
* ``set_oidc_config`` -- configure an OpenID Connect provider for single
  sign-on and wait for its RFC 7591 dynamic client registration to complete.
  Arguments: ``discovery_url``, ``initial_access_token``,
  ``https_certificate`` (the PEM-encoded provider CA), ``name`` (default
  ``SSO``), ``enable_oidc`` (default ``true``), ``provider_index`` (default
  ``1``), and ``registration_timeout`` (default ``600`` seconds). If
  ``discovery_url``, ``initial_access_token`` or ``https_certificate`` are
  omitted, the step uses ``[drac]oidc_discovery_url``,
  ``[drac]oidc_initial_access_token`` or
  ``[drac]oidc_https_certificate_file``.
  ``[drac]oidc_https_certificate_file`` is the path to a file containing the
  PEM-encoded certificate; the file is read each time the step runs, so it
  can be updated without restarting the conductor.
  ``https_certificate`` is optional: if it is not passed and
  ``[drac]oidc_https_certificate_file`` is unset (the default) or empty, no
  certificate is sent to the iDRAC.

Every step also accepts an ``extra_attributes`` argument -- a dictionary of
raw Dell OEM attribute name/value pairs merged into the PATCH -- so that
attribute names that differ between iDRAC firmware versions can be supplied
directly.

For example, to set the NTP servers on an active node with a service step
(no ramdisk is required, as these steps run entirely out of band)::

    openstack baremetal node service $NODE --disable-ramdisk --service-steps \
        '[{"interface": "management", "step": "set_ntp_servers",
           "args": {"ntp_servers": ["10.0.0.1", "10.0.0.2"],
                    "timezone": "US/Central"}}]'

The same steps can be bundled into a :doc:`runbook </admin/runbooks>` and
applied with ``openstack baremetal node service --runbook <RUNBOOK> $NODE``.
A runbook that configures OIDC must run the steps in this order:

#. ``set_dns_servers``, so the iDRAC can resolve the provider name.
#. ``set_ntp_servers``, so token and certificate validity checks use the
   correct time. For example, use ``["192.0.2.123", "192.0.2.124"]`` and
   timezone ``UTC``.
#. ``set_oidc_config``. Prefer configuring the discovery URL, initial access
   token and CA certificate in the conductor's ``[drac]`` config and omitting
   them from the runbook. iDRAC takes several minutes to discover the provider
   and register with it, so the step is asynchronous: the node waits in
   ``clean wait`` or ``service wait`` while a periodic task polls the
   registration status every
   ``[drac]query_oidc_registration_status_interval`` seconds. The step
   succeeds once iDRAC reports a successful registration response with HTTP
   status 201, and fails if iDRAC reports a failure or
   ``registration_timeout`` expires.

.. warning::
   Do not put ``initial_access_token`` in a runbook. Runbooks and node step
   state store step arguments, so a token passed as a step argument is exposed
   in plaintext in:

   * the node's ``clean_step`` or ``service_step`` field, in the database
     and in the API, while the step runs;
   * the node's ``driver_internal_info`` in the database;
   * the node's ``last_error`` and node history if the step fails;
   * conductor logs that record step arguments;
   * node notifications, when notifications are enabled;
   * runbooks stored in the database, if the token is placed in a runbook.

   Use ``[drac]oidc_initial_access_token`` instead, load it from protected
   service configuration, limit the token's lifetime and registration
   privileges, and rotate or revoke the token when it is no longer needed.

.. note::
   The attribute names used by these steps target iDRAC9. If a step reports
   that an attribute is unknown, supply the correct name for your firmware
   through ``extra_attributes``.

iDRAC9 and iDRAC10 tenant user
------------------------------

The ``idrac-redfish`` management interface provides the out-of-band steps
``configure_tenant_user`` (deploy, clean and service) and
``remove_tenant_users`` (clean and service). Each project gets its own
tenant account, derived from a master key and the project ID. No per-project
secret is stored.

Configure the master key
~~~~~~~~~~~~~~~~~~~~~~~~

Configure the path to a UTF-8 master key file:

.. code-block:: ini

   [drac]
   tenant_master_key_file = /etc/ironic/tenant-master/key

The file is read on every invocation, without interpolation or whitespace
removal, and must contain at least 32 characters. The username is derived
from the node's ``lessee`` project ID. The step fails before any BMC writes
if the node has no lessee; the ``owner`` is not used. The password is derived
with HMAC-SHA256 by ``ironic.common.tenant_user``. To look up a project's
credentials, run:

.. code-block:: console

   python -m ironic.common.tenant_user <project id> \
     --master-key-file /etc/ironic/tenant-master/key

Credentials are not accepted as step arguments or saved in node state.
Changing the master key changes every tenant password; rerun the step on each
node afterwards.

Configure accounts during deployment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``configure_tenant_user`` deploy step has priority zero by default.
Enable it explicitly through deployment steps or a
:doc:`deploy template </admin/node-deployment>`, using the arguments shown
below. The account belongs to the node's ``lessee`` project.
Automatic lessee assignment does not replace an existing lessee.

Configure an account manually
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For an existing instance, request ``configure_tenant_user`` as a service
step. It is also available as a clean step. Both run without a ramdisk.

``configure_tenant_user`` reuses the project's account in slots 6-16, or
selects the first free slot in that range. Accounts in that range with the
``t-`` username shape that belong to other projects, and duplicate accounts
for the same project, are removed first, so a node holds at most one tenant
account. Other accounts are never changed. The step fails before BMC writes
if no tenant slot is available. A typical step is:

.. code-block:: json

   {
     "interface": "management",
     "step": "configure_tenant_user",
     "args": {
       "role_name": "Tenant",
       "privileges": ["Login", "ConfigureSelf", "ConfigureComponents"],
       "oem_privileges": ["AccessVirtualConsole", "AccessVirtualMedia",
                          "ClearLogs"]
     }
   }

Roles and permissions
~~~~~~~~~~~~~~~~~~~~~

On iDRAC10, the required ``role_name`` argument selects the custom role to
create or update; the example uses ``Tenant``. Role names may contain only
ASCII letters, digits, underscores and hyphens. The ``privileges`` list must
not be empty; ``oem_privileges`` may be empty. Every run replaces both
privilege lists, including removal of privileges previously granted to the
role. This also affects other accounts using that role on the same BMC.
The role's permissions are read back before writing the account credentials.
The predefined role names ``Administrator``, ``Operator`` and ``ReadOnly``
are rejected before any BMC writes, regardless of case. Existing roles marked
``IsPredefined`` by the BMC cannot be modified. Role lookup ignores case.

The step is not atomic and does not roll back successful writes after a
failure. Stale tenant accounts are removed before the iDRAC10 role lookup
and update; a role failure leaves those accounts removed.
On iDRAC10, if writing credentials or account settings fails after
the role update, the role retains its new permissions, including for other
accounts using it. On both generations, credentials may be updated even if
the subsequent account settings write or readback fails. Inspect the BMC
state after a failure; rerunning the step reapplies the requested settings.

On iDRAC9, the same privilege lists are translated to the per-user
``Users.<slot>.Privilege`` bitmask. No named role is created, and
``role_name`` remains required but is unused. ``ConfigureSelf`` has no
independently configurable bit in this interface; it does not add a bit
or grant Configure Users. Other unrecognized privilege names are rejected
before changing the account. Each run replaces the full bitmask for the
selected user, including removal of previously granted privileges.

Both generations verify the applied account settings through readback.
The example omits ``ConfigureManager`` (Configure iDRAC) and
``ConfigureUsers`` while retaining ``ConfigureComponents`` (Control and
Configure System).

Slots 1-5 are reserved for operator-managed accounts and are never modified.
IPMI, SOL and SNMP access are disabled for the tenant account.

Remove tenant access
~~~~~~~~~~~~~~~~~~~~

``remove_tenant_users`` takes no arguments. It disables every account in
slots 6-16 with the ``t-`` username shape, then resets each slot so its
username, privileges, role and password hashes are cleared. The step fails if
any of these settings remain.

On iDRAC10, the step deletes each account through the Redfish
``AccountService``, then verifies that the username, role and password hashes
are cleared. A deleted iDRAC10 slot keeps the ``ReadOnly`` role, which counts
as removed only while the slot is blank and disabled with no credential
hashes. A retry after a partial failure skips slots that are already removed.

On iDRAC9, the step resets all slots with one Server Configuration Profile
import. The import must change a non-empty username to empty to clear leftover
privileges and hashes, so tracked slots with blank usernames first receive a
temporary ``t-`` username in the same PATCH that disables them. Imports use
``NoReboot``; the step does not power on or reboot the server.

The step waits asynchronously while the conductor polls the persisted import
task every ``[drac]query_tenant_reset_status_interval`` seconds (default 15),
including after a conductor restart. The step fails if the import fails, or is
still running or cannot be polled after ``[drac]tenant_reset_timeout`` seconds
(default 300). If the task cannot be polled or no longer exists, the Dell job
decides: a failed job fails the step,
a running or unreadable job is followed until the timeout, and a completed or
deleted job leaves the result to the account readback. Any other error while
checking a finished import fails the step.

Only one import runs at a time. The step first disables every tracked account
that still has a username, so access is revoked even if the step then has to
wait for or refuse an import. It then reads the iDRAC job queue. If the
node's last import is still unfinished, the step follows it instead of
starting another. If any other import is unfinished, or the job queue cannot
be read, the step fails; wait for the import to finish or run
``clear_job_queue``, then retry. When a step fails, its task marker is
dropped; a marker left by a callback timeout or abort is dropped when the next
tenant step starts. The node keeps the pending slots and its last import for
the retry.

A retry skips slots that an earlier import already reset, so it does not
import them again.

After an iDRAC9 reset import, both steps run again and rescan slots 6-16, so
cleaning also removes accounts that an interrupted configuration left behind.

Unfinished removals are recorded in the node's internal state and retried by
later removal or configuration attempts, even if the username was already
cleared. If a tracked slot now holds a non-tenant account, its marker is
dropped with a warning and the account is left untouched. Configuration
removes other tenant accounts first, then selects the slot from fresh
attributes.

When ``[drac]tenant_master_key_file`` is set, the step runs in priority-based
automated cleaning with priority 100, before ``erase_devices_metadata`` (99),
so tenant access is removed whenever a node is cleaned, for example after its
instance is deleted. Priority-based automated cleaning always boots the
ramdisk, even when every enabled step is out-of-band. Use
``[conductor]clean_step_priority_override`` to change the priority, or set it
to ``0`` to disable the step:

.. code-block:: ini

   [conductor]
   clean_step_priority_override = management.remove_tenant_users:0

If automated cleaning uses a runbook
(``[conductor]automated_cleaning_runbook``), add ``remove_tenant_users`` to it.
If every step in that runbook is out-of-band, cleaning skips the ramdisk.

SNMPv3 monitoring user
----------------------

The ``idrac-redfish`` management interface provides the out-of-band clean
and service step ``configure_snmpv3_user`` for configuring a local iDRAC
SNMPv3 monitoring account. Its priority is zero, so it runs only when
explicitly requested in cleaning, servicing, or a runbook. It requires no
ramdisk.

Configure a dedicated, high-entropy ``[drac]snmpv3_master_key`` of at least
32 characters through a protected conductor configuration file. The option
is marked secret. Keep the master separate from the BMC root-password master
and preserve it across conductor restarts. Restart conductors after changing
the configuration.

The step uses :ref:`snmpv3-credential-derivation` to derive separate
authentication and privacy passphrases for each node. The step reads the
Dell service tag from ``inventory.system_vendor.serial_number`` in stored
inspection data. Dell inspection populates this field from Redfish SKU.
Inspection must have completed before running this step. The service tag
must be seven alphanumeric characters, even when a username is supplied.
Invalid service tags and master keys are rejected before any BMC writes.

The username defaults to ``<prefix>-<lowercase service tag>``, where the
prefix comes from ``[drac]snmpv3_username_prefix`` (default ``uc``), giving
``uc-<lowercase service tag>`` out of the box. The prefix must be 1 to 16
lowercase ASCII letters or digits and affects only the username, not the
passphrase derivation. The optional ``[drac]snmpv3_username`` setting overrides
the derived username, and a step ``username`` argument takes precedence over
that setting. Username overrides do not affect the passphrase derivation.
Monitoring provisioning must use the same effective username and the shared
helper's passphrases.

The default user slot is 3, authentication protocol is SHA, and privacy
protocol is AES. Use a dedicated monitoring slot from 3 to 5 that is not used
by another account. For example, the following step configures slot 5:

.. code-block:: json

   {
     "interface": "management",
     "step": "configure_snmpv3_user",
     "args": {"slot": 5}
   }

The step sets the username and a random local login password, then configures
Login privilege only, disables IPMI and SOL access, sets the SNMPv3 protocols
and passphrases, and enables separate SNMPv3 passphrase use. The login
password is distinct from both SNMPv3 passphrases and is randomized on every
execution. Monitoring uses the derived SNMPv3 passphrases, which remain
stable for the same master and service tag.

Passphrases and the master are never accepted as step arguments or written
to Ironic node state. ``extra_attributes`` cannot override ``Users.*`` account
attributes. Dell attribute strings are redacted in request debug logs, and
BMC error bodies are omitted because they can echo submitted secrets.

Provision the matching credentials in the monitoring system using the shared
helper or lookup command described in :ref:`snmpv3-credential-derivation`.
The step configures the BMC only. Coordinate master rotation, master recovery,
or service-tag corrections with credential updates in the monitoring system.

RAID Interface
==============

See :doc:`/admin/raid` for more information on Ironic RAID support.

RAID interface of ``redfish`` hardware type can be used on iDRAC systems.
Compared to ``redfish`` RAID interface, using ``idrac-redfish`` adds:

* Waiting for real-time operations to be available on RAID controllers. When
  using ``redfish`` this is not guaranteed and reboots might be intermittently
  required to complete,
* Converting non-RAID disks to RAID mode if there are any,
* Clearing foreign configuration, if any, after deleting virtual disks.

The following properties are supported by the Redfish RAID
interface implementation:

.. NOTE::
  When using ``idrac-redfish`` for RAID interface iDRAC firmware greater than
  4.40.00.00 is required.

Mandatory properties
--------------------

* ``size_gb``: Size in gigabytes (integer) for the logical disk. Use ``MAX`` as
  ``size_gb`` if this logical disk is supposed to use the rest of the space available.
* ``raid_level``: RAID level for the logical disk. Valid values are
  ``0``, ``1``, ``5``, ``6``, ``1+0``, ``5+0`` and ``6+0``.

.. NOTE::
  ``JBOD`` and ``2`` are not supported, and will fail with reason: 'Cannot
  calculate spans for RAID level.'

Optional properties
-------------------

* ``is_root_volume``: Optional. Specifies whether this disk is a root volume.
  By default, this is ``False``.
* ``volume_name``: Optional. Name of the volume to be created. If this is not
  specified, it will be auto-generated.

Backing physical disk hints
---------------------------

See :doc:`/admin/raid` for more information on backing disk hints.

These are machine-independent information. The hints are specified for each
logical disk to help Ironic find the desired disks for RAID configuration.

* ``disk_type``
* ``interface_type``
* ``share_physical_disks``
* ``number_of_physical_disks``

Backing physical disks
----------------------

These are Dell RAID controller-specific values and must match the
names provided by the iDRAC.

* ``controller``: Mandatory. The name of the controller to use.
* ``physical_disks``: Optional. The names of the physical disks to use.

.. NOTE::
  ``physical_disks`` is a mandatory parameter if the property ``size_gb`` is set to ``MAX``.

Examples
--------

Creation of RAID ``1+0`` logical disk with six disks on one controller:

.. code-block:: json

  { "logical_disks":
    [ { "controller": "RAID.Integrated.1-1",
        "is_root_volume": "True",
        "physical_disks": [
          "Disk.Bay.0:Enclosure.Internal.0-1:RAID.Integrated.1-1",
          "Disk.Bay.1:Enclosure.Internal.0-1:RAID.Integrated.1-1",
          "Disk.Bay.2:Enclosure.Internal.0-1:RAID.Integrated.1-1",
          "Disk.Bay.3:Enclosure.Internal.0-1:RAID.Integrated.1-1",
          "Disk.Bay.4:Enclosure.Internal.0-1:RAID.Integrated.1-1",
          "Disk.Bay.5:Enclosure.Internal.0-1:RAID.Integrated.1-1"],
        "raid_level": "1+0",
        "size_gb": "MAX"}]}


Manual RAID Invocation
----------------------

The following command can be used to delete any existing RAID configuration.
It deletes all virtual disks/RAID volumes, unassigns all global and dedicated
hot spare physical disks, and clears foreign configuration:

.. code-block:: bash

  openstack baremetal node clean --clean-steps \
    '[{"interface": "raid", "step": "delete_configuration"}]' ${node_uuid}


The following command shows an example of how to set the target RAID
configuration:

.. code-block:: bash

  openstack baremetal node set --target-raid-config '{ "logical_disks":
    [ { "controller": "RAID.Integrated.1-1",
        "is_root_volume": true,
        "physical_disks": [
          "Disk.Bay.0:Enclosure.Internal.0-1:RAID.Integrated.1-1",
          "Disk.Bay.1:Enclosure.Internal.0-1:RAID.Integrated.1-1"],
        "raid_level": "0",
        "size_gb": "MAX"}]}' ${node_uuid}


The following command can be used to create a RAID configuration:

.. code-block:: bash

  openstack baremetal node clean --clean-steps \
    '[{"interface": "raid", "step": "create_configuration"}]' <node>


When the physical disk names or controller names are not known, the
following Python code example shows how the ``sushy`` library with Redfish can
be used to fetch the information directly from the Dell bare metal:

.. code-block:: python

  import sushy


  client = sushy.Sushy('https://192.168.1.1', username='root', password='calvin', verify=False)
  for s in client.get_system_collection().get_members():
    print("System: %(id)s" % {'id': s.identity})
    for c in system1.storage.get_members():
        print("\tController: %(id)s" % {'id': c.identity})
        for d in c.drives:
          print("\t\tDrive: %(id)s" % {'id': d.identity})

Vendor Interface
================

idrac-redfish
-------------

Through the ``idrac-redfish`` vendor passthru interface these methods are
available:

================  ============   ==============================================
Method Name       HTTP Method    Description
================  ============   ==============================================
``eject_media``   ``POST``       Eject a virtual media device. If no device is
                                 provided then all attached devices will be
                                 ejected. Optional argument: ``boot_device`` -
                                 the boot device to eject, either, ``cd``,
                                 ``dvd``, ``usb`` or ``floppy``.
================  ============   ==============================================

SupportAssist collections
~~~~~~~~~~~~~~~~~~~~~~~~~

The ``idrac-redfish`` vendor interface exposes SupportAssist operations for
iDRAC 9 and later, subject to the actions advertised by the installed firmware.
Configure a destination that the BMC can reach in ``ironic.conf``:

.. code-block:: ini

    [drac]
    support_assist_share_url = http://192.0.2.10/supportassist/

Supported schemes are ``http`` and ``https``. The URL contains the server
and destination directory, without credentials, query parameters or a fragment.
The path is relative to the server, and an explicit port is supported.
If the upload destination requires authentication, configure
``support_assist_share_username`` and ``support_assist_share_password``.
Otherwise, leave both unset.
The password option is secret. Collection callers cannot override the
destination or supply share credentials.

To use per-node directories, include ``{node_uuid}`` in the configured URL path,
for example ``http://192.0.2.10/supportassist/{node_uuid}/``. Ironic replaces it
with the node UUID; inspection data is not required. The destination must support
the configured directory layout. URLs without the placeholder are used as
configured. iDRAC retains its original archive filenames.

For HTTPS uploads, configure a hostname or IP address URL, for example
``https://diagnostics.example.com/supportassist/{node_uuid}/`` or
``https://192.0.2.10/supportassist/{node_uuid}/``. The destination certificate
must match the hostname or contain the IP address as an IP subject alternative
name. The destination must be trusted by iDRAC's existing outbound HTTPS
trust configuration. Certificate verification defaults to enabled for HTTPS
uploads. To explicitly disable it, pass ``verify_certificate=false`` to
``support_assist_collect``.
Collection leaves the configured trust certificates unchanged. With verification
enabled, an untrusted destination causes the collection or upload to fail.
Inspect the returned job status for upload errors.

To inspect installed outbound HTTPS trust without changing it, call the
``get_client_trust_certificate_fingerprints`` vendor method with ``GET`` and no
arguments. It returns ``{"fingerprints": ["..."]}``, containing sorted, unique,
lowercase hexadecimal SHA-256 fingerprints of the DER-encoded certificates.
A confirmed empty slot returns ``{"fingerprints": []}``. Export failures and
malformed bundles raise errors rather than reporting empty trust; malformed
bundle errors include the parsing reason. This method only reads installed
certificates; it does not verify the upload destination or provision trust.

To provision destination trust, use the explicit ``management`` clean or service
step ``add_client_trust_certificate`` with a ``certificate`` argument containing
PEM public trust certificates. The step retains every existing
``ClientTrustCertificate`` entry, adds missing entries, and verifies the exported
bundle. Repeating the step with an installed certificate performs no import.
If an update fails, the step attempts to restore and verify the original
populated bundle; a restoration failure requires operator recovery. Before
importing, the conductor logs the original bundle and its SHA-256
fingerprints at ``INFO`` level. Recovery errors include both failures and
identify the original bundle to restore from the conductor log. Firmware
must support exporting and retaining multiple PEM certificates. Keep a
recoverable copy of existing trust before provisioning a previously untested
firmware version. Changes made outside Ironic, such as through the iDRAC
UI, between export and import are not protected by the Ironic node lock.

Obtain the destination's root CA certificate from the CA's authenticated
distribution source. The destination server must present the intermediate
certificates needed to build a chain to that root. Create a service steps file
from the approved CA certificate or CA bundle:

.. code-block:: shell

    jq -n --rawfile certificate destination-ca.pem \
      '[{"interface":"management","step":"add_client_trust_certificate",
         "args":{"certificate":$certificate}}]' > trust-steps.json
    openstack baremetal node service --disable-ramdisk \
      --service-steps trust-steps.json NODE

Service steps require an active node. For a manageable node, use
``openstack baremetal node clean --disable-ramdisk --clean-steps
trust-steps.json NODE`` instead.

The explicit step only manages ``ClientTrustCertificate``. It does not change
other certificate types, client identities/private keys, or OIDC configuration.
OIDC uses its own ``OpenIDConnectServer.N.HttpsCertificate`` setting; neither
feature requires the other to be configured. Do not copy OIDC certificates into
a destination trust bundle unless they are independently required there.

CA trust allows destination leaf certificates to renew under the same trusted
CA without updating iDRAC trust. Provision additional CA trust before changing
to a chain that requires a different root. Preserve existing entries because
other outbound HTTPS consumers may depend on them. Verify an upload on the
installed iDRAC firmware. Collection does not retrieve or renew certificates.

The node must use the ``idrac-redfish`` vendor interface. Callers need the
existing node vendor-passthru API permissions, which default to the ``admin``
role with system scope. Operators use their own authorized credentials. The
available methods are:

.. list-table::
   :header-rows: 1
   :widths: 40 10 50

   * - Method
     - HTTP
     - Arguments and response
   * - ``get_client_trust_certificate_fingerprints``
     - GET
     - No arguments. Returns installed outbound HTTPS trust ``fingerprints``.
   * - ``support_assist_get_eula_status``
     - GET
     - No arguments. Returns ``accepted`` and original Dell ``details``.
   * - ``support_assist_accept_eula``
     - POST
     - No arguments. Explicitly accepts the EULA and returns Dell's response.
   * - ``support_assist_collect``
     - POST
     - Optional ``data_types`` (a JSON list, default ``["HWData"]``),
       ``filter_data`` (a JSON boolean, default ``false``), and
       ``verify_certificate`` (a JSON boolean, default ``true``; HTTPS only).
       Returns a ``task_monitor`` URI immediately.
   * - ``get_job_status``
     - GET
     - ``task_monitor``: the URI returned by an asynchronous operation. Reads
       one status response and returns ``is_processing``, ``task_state``,
       ``task_status``, ``percent_complete``, ``messages`` and Dell
       ``job_state`` when present.

``get_job_status`` is a generic task-status method available through the
``idrac-redfish`` vendor interface. It accepts node-relative
``/redfish/v1/TaskService/Tasks/<id>``,
``/redfish/v1/TaskService/TaskMonitors/<id>`` and
``/redfish/v1/Managers/iDRAC.Embedded.1/Oem/Dell/Jobs/<id>`` URIs, including
those returned by SupportAssist collection. It does not require SupportAssist
share configuration.

Check the EULA, and accept it explicitly if needed:

.. code-block:: console

    openstack baremetal node passthru call --http-method GET \
        <node> support_assist_get_eula_status
    openstack baremetal node passthru call --http-method POST \
        <node> support_assist_accept_eula

Start a collection, then poll the returned handle:

.. code-block:: console

    openstack baremetal node passthru call --http-method POST \
        --arg 'data_types=["HWData","DebugLogs"]' --arg filter_data=true \
        <node> support_assist_collect
    openstack baremetal node passthru call --http-method GET \
        --arg task_monitor=/redfish/v1/TaskService/TaskMonitors/JID_123 \
        <node> get_job_status

Collection selectors are ``HWData``, ``DebugLogs``, ``OSAppData``, ``TTYLogs``,
``TelemetryReports`` and ``GPULogs``. Availability and prerequisites depend on
the firmware and hardware; iDRAC reports unsupported requests. Filtering asks
iDRAC to remove identifying data and may affect the diagnostic content.

Collection does not implicitly accept the EULA or change OS-to-BMC settings.

The BMC writes the bundle directly to the configured share. Retrieve it from
that destination using the share's access controls. Ironic does not download,
store or return the bundle, and does not predict its filename. Retain the
returned task-monitor URI and poll while the BMC retains it; a completed
monitor can expire. A terminal state does not necessarily mean success:
inspect the state, status and messages for errors.

Known Issues
============

Nodes go into maintenance mode
------------------------------

After some period of time, nodes managed by the ``idrac`` hardware type may go
into maintenance mode in Ironic. This issue can be worked around by changing
the Ironic power state poll interval to 70 seconds. See
:oslo.config:option:`conductor.sync_power_state_interval` in ``/etc/ironic/ironic.conf``.

PXE reset with "factory_reset" BIOS clean step
----------------------------------------------

When using the ``UEFI boot mode`` with non-default PXE interface, the factory
reset can cause the PXE interface to be reset to default, which doesn't allow
the server to PXE boot for any further operations. This can cause a
``clean_failed`` state on the node or ``deploy_failed`` if you attempt to
deploy a node after this step. For now, the only solution is for the operator
to manually restore the PXE settings of the server for it to PXE boot again,
properly.
The problem is caused by the fact that with the ``UEFI boot mode``, the
``idrac`` uses BIOS settings to manage PXE configuration. This is not the case
with the ``BIOS boot mode`` where the PXE configuration is handled as a
configuration job on the integrated NIC itself, independently of the BIOS
settings.

.. _Ironic_RAID: https://docs.openstack.org/ironic/latest/admin/raid.html
.. _iDRAC: https://www.dell.com/idracmanuals

Timeout when powering off
-------------------------

Some servers might be slow when soft powering off and time out. The default retry count
is 6, resulting in 30 seconds timeout (the default retry interval set by
``post_deploy_get_power_state_retry_interval`` is 5 seconds).
To resolve this issue, increase the timeout to 90 seconds by setting the retry count to
18 as follows:

.. code-block:: ini

    [agent]
    post_deploy_get_power_state_retries = 18

Unable to mount remote share with iDRAC firmware before 4.40.40.00
------------------------------------------------------------------

When using iDRAC firmware 4.40.00.00 and consecutive versions before 4.40.40.00
with virtual media boot and new Virtual Console plug-in type eHTML5, there is
an error: "Unable to mount remote share". This is a known issue that is fixed
in 4.40.40.00 iDRAC firmware release. If cannot upgrade, then adjust settings
in iDRAC to use plug-in type HTML5. In iDRAC web UI go to Configuration ->
Virtual Console and select Plug-in Type to HTML5.

During upgrade to 4.40.00.00 or newer iDRAC firmware eHTML5 is automatically
selected if default plug-in type has been used and never changed. Systems that
have plug-in type changed will keep selected plug-in type after iDRAC firmware
upgrade.

Firmware update from Swift fails before 6.00.00.00
--------------------------------------------------

With iDRAC firmware prior to 6.00.00.00 and when using Swift to stage firmware
update files in Management interface ``firmware_update`` clean step of
``redfish`` or ``idrac`` hardware type, the cleaning fails with error
"An internal error occurred. Unable to complete the specified operation." in
iDRAC job. This is fixed in iDRAC firmware 6.00.00.00. If cannot upgrade, then
use HTTP service to stage firmware files for iDRAC.

