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

from tobiko.podified import _topology
from tobiko.tests.unit import _case

FQDN_HOSTNAME = 'master-0.ocp.openstack.lab'


class TestOcpNodeDisruptNode(_case.TobikoUnitTest):
    """Tests for OcpNode.disrupt_node node naming.

    Topology node names are the node hostname with the domain stripped,
    while Kubernetes node objects can be named with the FQDN. Every
    operation that addresses the node through Kubernetes (bootID lookup,
    ``oc debug node/...``, ``spec.nodeName`` pod filtering) has to use
    the node object name, that is the full hostname.
    """

    def setUp(self):
        super().setUp()
        self.mock_openshift = mock.patch.object(
            _topology, '_openshift').start()
        self.addCleanup(mock.patch.stopall)

    def create_node(self, hostname=FQDN_HOSTNAME):
        return _topology.OcpNode(topology=mock.Mock(),
                                 name='master-0',
                                 ssh_client=None,
                                 addresses=[],
                                 hostname=hostname)

    def test_uses_node_hostname(self):
        node = self.create_node()
        node.disrupt_node()
        self.mock_openshift.get_ocp_node_boot_id.assert_called_once_with(
            FQDN_HOSTNAME)
        self.mock_openshift.disrupt_ocp_node.assert_called_once_with(
            FQDN_HOSTNAME, mock.ANY)
        self.mock_openshift.wait_for_ocp_node_rebooted.assert_called_once_with(
            FQDN_HOSTNAME, mock.ANY)
        self.mock_openshift.wait_for_ocp_node_pods_running.\
            assert_called_once_with(FQDN_HOSTNAME)

    def test_falls_back_to_node_name(self):
        node = self.create_node(hostname=None)
        node.disrupt_node()
        self.mock_openshift.get_ocp_node_boot_id.assert_called_once_with(
            'master-0')
