# Copyright (c) 2026 Red Hat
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
from __future__ import absolute_import

import abc

import testtools
from oslo_log import log

import tobiko
from tobiko.openstack import keystone
from tobiko.openstack import neutron
from tobiko.openstack import octavia
from tobiko.openstack import stacks


LOG = log.getLogger(__name__)


class DualStackTrafficMixin(metaclass=abc.ABCMeta):
    """Dual-stack VIP traffic test for an Octavia provider.

    Create a load balancer with one IPv4 and one IPv6 VIP and the backend
    servers as pool members (IPv4 and IPv6 members for OVN, IPv4 members for
    amphora), then verify traffic to both VIP addresses.

    Both VIPs are allocated on the dual-stack tenant network shared with the
    backend servers, so the external (provider) network does not need to be
    dual-stack. Traffic is sent from a client VM on that same tenant network
    (reached by tobiko through its floating IP), which is not a pool member.

    Subclasses must implement :meth:`deploy_lb`.
    """
    lb = None
    listener = None
    pool = None
    server_stack = tobiko.required_fixture(
        stacks.OctaviaServerStackFixture)
    other_server_stack = tobiko.required_fixture(
        stacks.OctaviaOtherServerStackFixture)
    client_stack = tobiko.required_fixture(
        stacks.OctaviaClientServerStackFixture)

    def setUp(self):
        # pylint: disable=no-member
        super(DualStackTrafficMixin, self).setUp()

        network_stack = self.server_stack.network_stack
        self.lb, self.listener, self.pool = self.deploy_lb(
            vip_subnet_id=network_stack.ipv4_subnet_id,
            additional_vip_subnet_id=network_stack.ipv6_subnet_id,
            servers_stacks=[self.server_stack, self.other_server_stack]
        )

    @abc.abstractmethod
    def deploy_lb(self, **kwargs):
        """Deploy the dual-stack LB of the provider under test.

        :returns: ``(load_balancer, listener, pool)``
        """

    def test_ipv4_and_ipv6_vip_traffic(self):
        """Send traffic to the IPv4 and IPv6 VIPs."""
        timeout = 300
        servers_count = 2  # server_stack + other_server_stack
        common = dict(
            pool_id=self.pool.id,
            lb_algorithm=self.pool.lb_algorithm,
            protocol=self.listener.protocol,
            port=self.listener.protocol_port,
            timeout=timeout,
            members_count=servers_count,
            ssh_client=self.client_stack.ssh_client,
        )
        vip_v4 = octavia.ipv4_vip_from_load_balancer(self.lb)
        self.assertIsNotNone(vip_v4,
                             'No IPv4 VIP address on load balancer')
        octavia.verify_lb_traffic(ip_address=vip_v4, **common)
        vip_v6 = octavia.ipv6_vip_from_load_balancer(self.lb)
        self.assertIsNotNone(vip_v6,
                             'No IPv6 VIP address on load balancer')
        octavia.verify_lb_traffic(ip_address=vip_v6, **common)


# NOTE: decorators are evaluated top-to-bottom at runtime, so the outermost
# (topmost) predicate runs first. Keep skip_if_missing_service first so the
# test is skipped when Octavia is absent before any Octavia API is queried
# (e.g. by skip_unless_lb_supports_additional_vips).
@keystone.skip_if_missing_service(name='octavia')
@neutron.skip_unless_is_ovn()
@octavia.skip_unless_has_dual_stack_tenant
@octavia.skip_unless_lb_supports_additional_vips
class OctaviaOVNDualStackTrafficTest(DualStackTrafficMixin,
                                     testtools.TestCase):
    """Octavia OVN provider dual-stack VIP traffic test."""

    def deploy_lb(self, **kwargs):
        return octavia.deploy_dual_stack_ovn_lb(**kwargs)


@keystone.skip_if_missing_service(name='octavia')
@octavia.skip_unless_has_dual_stack_tenant
@octavia.skip_unless_lb_supports_additional_vips
class OctaviaAmphoraDualStackTrafficTest(DualStackTrafficMixin,
                                         testtools.TestCase):
    """Octavia amphora provider dual-stack VIP traffic test."""

    def deploy_lb(self, **kwargs):
        return octavia.deploy_dual_stack_amphora_lb(**kwargs)
