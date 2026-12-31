#    Copyright (C) 2015 Intel Corporation. All Rights Reserved.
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

from ironic.common import state_machine
from ironic.common import states
from ironic.tests import base


class StatesTest(base.TestCase):

    def test_state_values_length(self):
        """test_state_values_length

        State values can be a maximum of 15 characters because they are stored
        in the database and the size of the database entry is 15 characters.
        This is specified in db/sqlalchemy/models.py

    """
        for key, value in states.__dict__.items():
            # Assumption: A state variable name is all UPPERCASE and contents
            # are a string.
            if key.upper() == key and isinstance(value, str):
                self.assertLessEqual(
                    len(value), 15,
                    "Value for state: {} is greater than 15 characters".format(
                        key))


class CleanStateMachineTest(base.TestCase):

    def _machine(self, state, target=None):
        m = state_machine.machine.copy()
        m.initialize(start_state=state, target_state=target)
        return m

    def test_clean_from_available(self):
        m = self._machine(states.AVAILABLE)
        m.process_event('clean', target_state=states.AVAILABLE)
        self.assertEqual(states.CLEANING, m.current_state)
        self.assertEqual(states.AVAILABLE, m.target_state)

    def test_clean_from_available_done(self):
        m = self._machine(states.CLEANING, states.AVAILABLE)
        m.process_event('done')
        self.assertEqual(states.AVAILABLE, m.current_state)

    def test_clean_from_manageable_unchanged(self):
        m = self._machine(states.MANAGEABLE)
        m.process_event('clean', target_state=states.MANAGEABLE)
        self.assertEqual(states.CLEANING, m.current_state)
        m.process_event('manage')
        self.assertEqual(states.MANAGEABLE, m.current_state)

    def _fail_clean_from_available(self, event='fail', wait=False):
        m = self._machine(states.AVAILABLE)
        m.process_event('clean', target_state=states.AVAILABLE)
        if wait:
            m.process_event('wait')
        m.process_event(event)
        self.assertEqual(states.CLEANFAIL, m.current_state)
        self.assertEqual(states.AVAILABLE, m.target_state)
        return m

    def test_clean_from_available_fail(self):
        self._fail_clean_from_available()

    def test_clean_from_available_abort(self):
        self._fail_clean_from_available(event='abort', wait=True)

    def test_clean_from_available_fail_no_direct_recovery(self):
        # A failed node cannot go back to AVAILABLE, nor be cleaned again,
        # without first moving to MANAGEABLE.
        m = self._fail_clean_from_available()
        for event in ('provide', 'clean', 'done'):
            self.assertFalse(m.is_actionable_event(event), event)

    def test_clean_from_available_fail_recover_with_provide(self):
        # Recovery: move to MANAGEABLE, then provide, which runs automated
        # cleaning before the node returns to AVAILABLE.
        m = self._fail_clean_from_available()
        m.process_event('manage')
        self.assertEqual(states.MANAGEABLE, m.current_state)
        m.process_event('provide')
        self.assertEqual(states.CLEANING, m.current_state)
        self.assertEqual(states.AVAILABLE, m.target_state)
        m.process_event('done')
        self.assertEqual(states.AVAILABLE, m.current_state)

    def test_clean_from_available_fail_retry_from_manageable(self):
        # Retrying manual cleaning from MANAGEABLE returns the node to
        # MANAGEABLE, not AVAILABLE.
        m = self._fail_clean_from_available()
        m.process_event('manage')
        m.process_event('clean', target_state=states.MANAGEABLE)
        self.assertEqual(states.CLEANING, m.current_state)
        self.assertEqual(states.MANAGEABLE, m.target_state)
        m.process_event('manage')
        self.assertEqual(states.MANAGEABLE, m.current_state)
