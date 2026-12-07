# Copyright 2026 Red Hat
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
from __future__ import absolute_import

from unittest import mock

import tobiko
from tobiko.podified import _openshift
from tobiko.tests.unit import _case


class TestHasCompactOcpCluster(_case.TobikoUnitTest):
    """Tests for has_compact_ocp_cluster function.

    A compact OCP cluster is one where master nodes are also labeled as
    workers, so rebooting all controller nodes at once would reboot every
    master simultaneously and break etcd quorum.
    """

    def setUp(self):
        super().setUp()
        self.mock_list_ocp_nodes = mock.patch.object(
            _openshift, 'list_ocp_nodes')
        self.mock_list_ocp_nodes = self.mock_list_ocp_nodes.start()
        self.addCleanup(mock.patch.stopall)

    def test_standard_cluster(self):
        """Masters and workers are disjoint sets: not compact."""
        self.mock_list_ocp_nodes.return_value = [
            {'roles': ['node-role.kubernetes.io/master']},
            {'roles': ['node-role.kubernetes.io/master']},
            {'roles': ['node-role.kubernetes.io/master']},
            {'roles': ['node-role.kubernetes.io/worker']},
            {'roles': ['node-role.kubernetes.io/worker']},
        ]
        self.assertFalse(_openshift.has_compact_ocp_cluster())

    def test_compact_cluster(self):
        """Masters that are also workers: compact."""
        master_worker_roles = [
            'node-role.kubernetes.io/master',
            'node-role.kubernetes.io/worker',
        ]
        self.mock_list_ocp_nodes.return_value = [
            {'roles': master_worker_roles},
            {'roles': master_worker_roles},
            {'roles': master_worker_roles},
            {'roles': ['node-role.kubernetes.io/worker']},
        ]
        self.assertTrue(_openshift.has_compact_ocp_cluster())

    def test_no_nodes(self):
        """Empty node list: not compact."""
        self.mock_list_ocp_nodes.return_value = []
        self.assertFalse(_openshift.has_compact_ocp_cluster())


class TestGetControlplaneName(_case.TobikoUnitTest):

    def setUp(self):
        super().setUp()
        self.mock_oc = mock.patch.object(_openshift, 'oc').start()
        self.addCleanup(mock.patch.stopall)

    def test_get_controlplane_name(self):
        self.mock_oc.selector.return_value.qname.return_value = (
            'openstackcontrolplane/controlplane')
        self.assertEqual(
            'controlplane', _openshift.get_controlplane_name())


class TestAssertControlplaneReady(_case.TobikoUnitTest):

    def setUp(self):
        super().setUp()
        self.mock_get_name = mock.patch.object(
            _openshift, 'get_controlplane_name').start()
        self.mock_get_name.return_value = 'controlplane'
        self.mock_oc = mock.patch.object(_openshift, 'oc').start()
        self.addCleanup(mock.patch.stopall)

    def _set_conditions(self, conditions):
        cp_obj = mock.Mock()
        cp_obj.as_dict.return_value = {'status': {'conditions': conditions}}
        self.mock_oc.selector.return_value.objects.return_value = [cp_obj]

    def test_controlplane_ready(self):
        self._set_conditions([{'type': 'Ready', 'status': 'True'}])
        _openshift.assert_controlplane_ready()

    def test_controlplane_not_ready(self):
        self._set_conditions([{'type': 'Ready', 'status': 'False'}])
        self.assertRaises(
            _openshift.OcpControlPlaneNotReady,
            _openshift.assert_controlplane_ready)


class TestGetOpenstackControlplane(_case.TobikoUnitTest):
    """Tests for get_openstack_controlplane.

    Looks up the OpenStackControlPlane CR via openshift_client. Returns the
    first object when present; raises OcpControlPlaneNotFound when none.
    """

    def setUp(self):
        super().setUp()
        self.mock_oc = mock.patch.object(_openshift, 'oc').start()
        self.addCleanup(mock.patch.stopall)

    def test_returns_first_controlplane(self):
        controlplane = mock.Mock()
        self.mock_oc.selector.return_value.objects.return_value = [
            controlplane]
        self.assertIs(
            controlplane, _openshift.get_openstack_controlplane())

    def test_raises_when_missing(self):
        self.mock_oc.selector.return_value.objects.return_value = []
        self.assertRaises(
            _openshift.OcpControlPlaneNotFound,
            _openshift.get_openstack_controlplane)


class TestGetOpenstackControlplaneSpec(_case.TobikoUnitTest):
    """Tests for get_openstack_controlplane_spec.

    Convenience wrapper that returns the CR ``spec`` dict, or ``{}`` when
    ``spec`` is missing.
    """

    def setUp(self):
        super().setUp()
        self.mock_get = mock.patch.object(
            _openshift, 'get_openstack_controlplane').start()
        self.addCleanup(mock.patch.stopall)

    def test_returns_spec(self):
        controlplane = mock.Mock()
        controlplane.as_dict.return_value = {
            'spec': {'designate': {'enabled': True}}}
        self.mock_get.return_value = controlplane
        self.assertEqual(
            {'designate': {'enabled': True}},
            _openshift.get_openstack_controlplane_spec())

    def test_returns_empty_when_spec_missing(self):
        controlplane = mock.Mock()
        controlplane.as_dict.return_value = {}
        self.mock_get.return_value = controlplane
        self.assertEqual({}, _openshift.get_openstack_controlplane_spec())


class TestPatchOpenstackControlplane(_case.TobikoUnitTest):
    """Tests for patch_openstack_controlplane.

    Merge-patches the OpenStackControlPlane CR. On OpenShift API errors the
    helper raises OcpControlPlanePatchFailed.
    """

    def setUp(self):
        super().setUp()
        self.mock_get = mock.patch.object(
            _openshift, 'get_openstack_controlplane').start()
        self.mock_oc = mock.patch.object(_openshift, 'oc').start()
        # Real Exception subclass so "except oc.OpenShiftPythonException" works
        # while oc itself is mocked.
        self.openshift_error = type(
            'OpenShiftPythonException', (Exception,), {})
        self.mock_oc.OpenShiftPythonException = self.openshift_error
        self.controlplane = mock.Mock()
        self.mock_get.return_value = self.controlplane
        self.addCleanup(mock.patch.stopall)

    def test_patches_with_merge_strategy(self):
        patch_body = {'spec': {'designate': {}}}
        _openshift.patch_openstack_controlplane(patch_body)
        self.controlplane.patch.assert_called_once_with(
            patch_body, strategy='merge')

    def test_raises_on_openshift_error(self):
        self.controlplane.patch.side_effect = self.openshift_error('boom')
        self.assertRaises(
            _openshift.OcpControlPlanePatchFailed,
            _openshift.patch_openstack_controlplane,
            {'spec': {}})


def _make_pod(name, phase, ready=None):
    status: dict = {'phase': phase}
    if ready is not None:
        status['conditions'] = [{'type': 'Ready',
                                 'status': 'True' if ready else 'False'}]
    pod = mock.Mock()
    pod.name.return_value = name
    pod.as_dict.return_value = {'status': status}
    return pod


class TestIsPodHealthy(_case.TobikoUnitTest):
    # These tests exercise the private _is_pod_healthy() helper directly.
    # pylint: disable=protected-access

    def test_succeeded_phase(self):
        pod = _make_pod('job-1', 'Succeeded')
        self.assertTrue(_openshift._is_pod_healthy(pod))

    def test_running_and_ready(self):
        pod = _make_pod('api-0', 'Running', ready=True)
        self.assertTrue(_openshift._is_pod_healthy(pod))

    def test_running_and_not_ready(self):
        pod = _make_pod('manila-scheduler-1', 'Running', ready=False)
        self.assertFalse(_openshift._is_pod_healthy(pod))

    def test_running_without_ready_condition(self):
        pod = _make_pod('api-0', 'Running')
        self.assertFalse(_openshift._is_pod_healthy(pod))

    def test_pending_phase(self):
        pod = _make_pod('api-0', 'Pending')
        self.assertFalse(_openshift._is_pod_healthy(pod))


class TestAssertOcpPodsRunning(_case.TobikoUnitTest):

    def setUp(self):
        super().setUp()
        self.mock_get_pods = mock.patch.object(
            _openshift, 'get_pods').start()
        self.addCleanup(mock.patch.stopall)

    def test_all_pods_healthy(self):
        self.mock_get_pods.return_value = [
            _make_pod('api-0', 'Running', ready=True),
            _make_pod('job-0', 'Succeeded'),
        ]
        _openshift.assert_ocp_pods_running()

    def test_unhealthy_pod_raises(self):
        self.mock_get_pods.return_value = [
            _make_pod('manila-scheduler-1', 'Running', ready=False),
        ]
        ex = self.assertRaises(
            _openshift.OcpPodsNotRunning, _openshift.assert_ocp_pods_running)
        self.assertIn('manila-scheduler-1 (Running)', str(ex))


class TestWaitForAllOcpPodsRunning(_case.TobikoUnitTest):
    """Regression coverage for the Galera-disruption health-check race.

    After a Galera disruption, consumer pods (e.g. manila-scheduler) can
    stay Running-but-NotReady for a while after the DB cluster itself is
    already reported healthy. wait_for_all_ocp_pods_running() must retry
    instead of failing on the first unhealthy snapshot.
    """

    def setUp(self):
        super().setUp()
        self.mock_get_pods = mock.patch.object(
            _openshift, 'get_pods').start()
        self.addCleanup(mock.patch.stopall)

    def test_waits_until_pods_become_ready(self):
        self.patch_time()
        self.mock_get_pods.side_effect = [
            [_make_pod('manila-scheduler-1', 'Running', ready=False)],
            [_make_pod('manila-scheduler-1', 'Running', ready=False)],
            [_make_pod('manila-scheduler-1', 'Running', ready=True)],
        ]
        _openshift.wait_for_all_ocp_pods_running(timeout=60)
        self.assertEqual(3, self.mock_get_pods.call_count)

    def test_raises_after_timeout(self):
        self.patch_time(time_increment=100.)
        self.mock_get_pods.return_value = [
            _make_pod('manila-scheduler-1', 'Running', ready=False),
        ]
        self.assertRaises(
            tobiko.RetryTimeLimitError,
            _openshift.wait_for_all_ocp_pods_running, timeout=60)


class TestGetOcpNodeBootId(_case.TobikoUnitTest):

    def setUp(self):
        super().setUp()
        self.mock_oc = mock.patch.object(_openshift, 'oc').start()
        self.addCleanup(mock.patch.stopall)

    def test_returns_boot_id(self):
        node = mock.Mock()
        node.as_dict.return_value = {
            'status': {'nodeInfo': {'bootID': 'a4f1'}}}
        self.mock_oc.selector.return_value.objects.return_value = [node]
        self.assertEqual('a4f1',
                         _openshift.get_ocp_node_boot_id('master-0'))

    def test_raises_when_node_is_not_found(self):
        """A wrong node name must not surface as IndexError."""
        self.mock_oc.selector.return_value.objects.return_value = []
        ex = self.assertRaises(
            _openshift.OcpNodeNotFound,
            _openshift.get_ocp_node_boot_id, 'master-0')
        self.assertIn('master-0', str(ex))
