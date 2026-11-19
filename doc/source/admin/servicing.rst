.. _servicing:

==============
Node servicing
==============

Overview
========

In order to better enable operators to modify existing nodes, Ironic has
introduced the model of Node Servicing, where you can take a node in
``active`` or ``available`` state, modify it using steps similar to Deploy
Steps or manual cleaning through the Cleaning subsystem. A node is returned to
the state it was serviced from once servicing completes.

Servicing a node in ``available`` state is intended for work such as
updating the firmware of nodes which are waiting to be deployed, without
taking them out of the pool of deployable nodes for longer than necessary.
The node is returned straight to ``available``: it is **not** cleaned
afterwards. Operators control which service steps can be run, and are
responsible for those steps leaving the node in a state fit for the next
deployment. If servicing of such a node fails and is aborted, the node is
moved to ``manageable`` instead, as it may have been left in any state. It
has to be cleaned, using the ``provide`` verb, before it can be deployed.

For more information on cleaning, please see :ref:`cleaning`.

Major differences
=================

Service steps do not contain an automatic execution model, which is intrinisc
to the standard deployment and "automated" cleaning workflows. This *may*
change at some point in the future.

This also means that while a priority value *can* be supplied, it is not
presently utilized.

Similarities to Cleaning and Deployment
=======================================

Similar to Clean and Deploy steps, when invoked an operator can validate
the current running steps by viewing the ``driver_internal_info`` field
looking for a ``service_steps`` field. The *current* step being executed
can be viewed using the baremetal node ``service_step`` field, which is a
top level field.

Service steps are internally decorated on driver interface methods utilizing
decorator. This means service steps do not *automatically* expose clean and
deploy steps to be executed at any time. The Ironic development team took a
cautious and intentional approach behind methods which are decorated. Besides,
some clean and deployment steps are geared explicitly for operating in
that mode, and would not be suitable to be triggered outside of the
original workflow it was designed for use in.

Available Steps
===============


Executing Service Steps
=======================

In order for manual cleaning to work, you may need to configure a
`Servicing Network`_.

Starting manual servicing via API
---------------------------------

Servicing can only be performed when a node is in the ``active`` or
``available`` provision state. The REST API request to initiate it is
available in API version 1.87 and higher, and servicing a node in the
``available`` provision state requires API version 1.116 or higher::

    PUT /v1/nodes/<node_ident>/states/provision

(Additional information is available `here <https://docs.openstack.org/api-ref/baremetal/index.html?expanded=change-node-provision-state-detail#change-node-provision-state>`_.)

This API will allow operators to put a node directly into ``servicing``
provision state from ``active`` or ``available`` provision state via
'target': 'service'.
The PUT will also require the argument 'service_steps' to be specified. This
is an ordered list of steps. A step is represented by a
dictionary (JSON), in the form::

  {
      "interface": "<interface>",
      "step": "<name of step>",
      "args": {"<arg1>": "<value1>", ..., "<argn>": <valuen>}
  }

The 'interface' and 'step' keys are required for all steps. If a servicing step
method takes keyword arguments, the 'args' key may be specified. It
is a dictionary of keyword variable arguments, with each keyword-argument entry
being <name>: <value>.

If any step is missing a required keyword argument, servicing will not be
performed and the node will be put in ``service failed`` provision state
with an appropriate error message.

If, during the servicing process, a service step determines that it has
incorrect keyword arguments, all earlier steps will be performed and then the
node will be put in ``service failed`` provision state with an appropriate
error message.

An example of the request body for this API::

  {
    "target":"service",
    "service_steps": [{
      "interface": "raid",
      "step": "apply_configuration",
      "args": {"create_nonroot_volumes": True}
    },
    {
      "interface": "vendor",
      "step": "send_raw",
      "args": {"raw_bytes": "0x00 0x00 0x00 0x00"}
    }]
  }

In the above example, the node's RAID interface would apply the set RAID
configuration, and then the vendor interface's ``send_raw`` step would be
called to send a raw command to the BMC. Please note, ``send_raw`` is only
available for the ``ipmi`` hardware type.

Alternatively, you can specify a runbook instead of service_steps::

  {
    "target":"service",
    "runbook": "<runbook_name_or_uuid>"
  }

The specified runbook must match one of the node's traits to be used.

Starting servicing via "openstack baremetal" CLI
------------------------------------------------

Servicing is available via the ``baremetal node service`` command,
starting with Bare Metal API version 1.87.

The argument ``--service-steps`` must be specified. Its value is one of:

- a JSON string
- path to a JSON file whose contents are passed to the API
- '-', to read from stdin. This allows piping in the service steps.
  Using '-' to signify stdin is common in Unix utilities.

Examples of doing this with a JSON string::

    baremetal node service <node> \
        --service-steps '[{"interface": "deploy", "step": "example_task"}]'

Or with a file::

    baremetal node service <node> \
        --service-steps my-service-steps.txt

Or with stdin::

    cat my-clean-steps.txt | baremetal node service <node> \
        --service-steps -

Using Runbooks for Servicing
----------------------------
Similar to manual cleaning, you can use runbooks for node servicing.
Runbooks provide a predefined list of service steps associated with nodes
via traits.

To use a runbook for servicing:

    baremetal node service <node> --runbook <runbook_name_or_uuid>

Ensure that the runbook matches one of the node's traits before using it
for servicing. For more information on the runbook API usage, see :ref:`runbooks`.

Aborting failed servicing
-------------------------

After a service step fails, check the node's maintenance status. If
maintenance is enabled, clear it before requesting an abort; this also
clears the service failure fault.

For a node serviced from ``available``, abort tears down servicing before
moving the node to ``manageable``. If teardown fails, the node remains in
``service failed`` with target ``available``, so the abort can be retried.
If ``service_step`` is still populated when teardown fails, for example
when aborting an ongoing step or after a deferred abort, the error handler
sets maintenance again. Clear maintenance again before retrying the abort.

Failures handled by the servicing error handler clear ``service_step``.
A subsequent abort teardown failure therefore does not by itself re-enable
maintenance. Asynchronous failures reported by the Ironic Python Agent
(IPA) can instead leave ``service_step`` populated without enabling
maintenance or setting a service failure fault. An abort teardown failure
can then enable maintenance as described above. Check the node's
maintenance status before retrying.

Available Steps in Ironic
-------------------------

ipmi hardware type
~~~~~~~~~~~~~~~~~~

vendor.send_raw
^^^^^^^^^^^^^^^

This step is covered in the :doc:`/admin/drivers/ipmitool` documentation
and is usable as a service step in addition to a deploy step.

redfish hardware type
~~~~~~~~~~~~~~~~~~~~~

bios.apply_configuration
^^^^^^^^^^^^^^^^^^^^^^^^

This is covered in the :ref:`bios` configuration documentation as it
started as a cleaning step. It is a standardized cross-interface name.

management.update_firmware
^^^^^^^^^^^^^^^^^^^^^^^^^^

This step is covered in the :doc:`/admin/drivers/redfish` and is intended
to facilitate firmware updates via the BMC.

raid.apply_configuration
^^^^^^^^^^^^^^^^^^^^^^^^

This step is covered in the :doc:`/admin/drivers/redfish` and is intended
to facilitate applying raid configuration.

raid.delete_configuration
^^^^^^^^^^^^^^^^^^^^^^^^^

This step is covered in the :doc:`/admin/drivers/redfish` and is intended
to delete configuration.

Agent
~~~~~

raid.apply_configuration
^^^^^^^^^^^^^^^^^^^^^^^^

This is the standardized RAID passthrough interface for the agent, and can
be leveraged like other RAID interfaces.

Neutron Network Interface
~~~~~~~~~~~~~~~~~~~~~~~~~~

network.reattach_networking
^^^^^^^^^^^^^^^^^^^^^^^^^^^

This service step reattaches tenant networking on an active node without
requiring a reboot or IPA deployment. This is useful for advanced networking
scenarios such as VXLAN topology changes, network infrastructure migrations,
or recovering from network binding failures.

**Key characteristics:**

- Does **not** require IPA ramdisk (``requires_ramdisk=False``)
- Does **not** reboot the instance
- Preserves VIF attachments while refreshing Neutron port bindings
- Supports Smart NIC ports with proper agent synchronization
- Typically completes in seconds

**When to use:**

- VXLAN network topology reconfiguration
- Physical network segment migrations
- Network binding state recovery
- Switch reconfiguration without downtime

**Usage example:**

.. code-block:: console

  $ openstack baremetal node service <node-uuid> \
      --service-steps '[{"interface": "network", "step": "reattach_networking"}]'

For detailed troubleshooting guidance and additional information, see
:ref:`troubleshooting` section "Reattaching networking on active instances".

**Requirements:**

- Node must be in ``active`` state
- Node must use ``network_interface=neutron``
- Node's ports must have existing tenant VIF attachments
- No arguments required

Available steps in Ironic-Python-Agent
--------------------------------------

.. note::
   Steps available from the agent will be populated once support has
   merged in the agent to expose the steps to the ironic deployment.

Servicing Network
=================

For nodes using the ``neutron`` network interface, ramdisk-based servicing
requires a servicing network. Set
:oslo.config:option:`neutron.servicing_network` to a Neutron network UUID or
unique name, or set ``driver_info.servicing_network`` on the node. This
network is used to boot the servicing ramdisk. The
:oslo.config:option:`neutron.provisioning_network` setting is not used as a
fallback.
