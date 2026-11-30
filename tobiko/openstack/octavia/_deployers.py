# Copyright (c) 2023 Red Hat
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

import typing

from oslo_log import log

import tobiko
from tobiko import config
from tobiko.openstack import octavia
from tobiko.openstack import neutron
from tobiko.openstack.octavia import _client
from tobiko.openstack.octavia import _constants
from tobiko.openstack.octavia import _waiters

CONF = config.CONF
LOG = log.getLogger(__name__)


def get_external_subnet(ip_version=4):
    kw = {'router:external': True}
    if len(neutron.list_networks(**{'router:external': True})) > 1:
        kw['name'] = CONF.tobiko.neutron.external_network

    try:
        ext_subnet_list = neutron.find_network(**kw)['subnets']
    except tobiko.ObjectNotFound:
        LOG.warning('External network not found')
        return None

    for ext_subnet_id in ext_subnet_list:
        try:
            subnet = neutron.find_subnet(id=ext_subnet_id,
                                         ip_version=ip_version)
        except tobiko.ObjectNotFound:
            continue
        else:
            return subnet

    LOG.warning('External subnet with IP version %d not found', ip_version)


def has_dual_stack_tenant_network() -> bool:
    """Return True if tenant networks get both IPv4 and IPv6 subnets.

    Tobiko tenant networks (see ``stacks.NetworkStackFixture``) get an IPv4
    and an IPv6 subnet on the same network when both
    ``tobiko.neutron.ipv4_cidr`` and ``tobiko.neutron.ipv6_cidr`` are set.
    """
    return bool(CONF.tobiko.neutron.ipv4_cidr and
                CONF.tobiko.neutron.ipv6_cidr)


skip_unless_has_dual_stack_tenant = tobiko.skip_unless(
    'Dual-stack tenant network (IPv4 and IPv6 subnets on the same network) '
    'not available',
    has_dual_stack_tenant_network)


skip_unless_lb_supports_additional_vips = tobiko.skip_unless(
    'Octavia API does not support load balancer additional_vips '
    '(requires API microversion 2.26 or newer)',
    _client.has_lb_additional_vips_support)


def ipv6_vip_from_load_balancer(
        lb: typing.Any) -> typing.Optional[str]:
    """Return the IPv6 address from an LB's primary or additional VIPs."""
    return _client.find_ipv6_vip_on_load_balancer(lb)


def ipv4_vip_from_load_balancer(
        lb: typing.Any) -> typing.Optional[str]:
    """Return the IPv4 address from an LB's primary or additional VIPs."""
    return _client.find_ipv4_vip_on_load_balancer(lb)


def _create_dual_stack_ovn_load_balancer(
        lb_name: str,
        provider: str,
        vip_subnet_id: str,
        additional_vip_subnet_id: str) -> typing.Any:
    lb_kwargs = {
        'provider': provider,
        'vip_subnet_id': vip_subnet_id,
        'additional_vips': [{'subnet_id': additional_vip_subnet_id}],
        'name': lb_name,
    }
    lb = octavia.create_load_balancer(lb_kwargs)
    octavia.wait_for_status(object_id=lb.id)
    LOG.debug('Loadbalancer %s was deployed successfully with id %s',
              lb.name, lb.id)
    return lb


def ensure_dual_stack_ovn_load_balancer(
        lb_name: str,
        provider: str,
        vip_subnet_id: str,
        additional_vip_subnet_id: str) -> typing.Any:
    """Find or create a dual-stack OVN load balancer.

    :param vip_subnet_id: subnet where the primary VIP is allocated
    :param additional_vip_subnet_id: subnet where the additional VIP is
        allocated; it must be on the same network, and the subnets together
        must provide IPv4 and IPv6
    """
    lb = octavia.find_load_balancer(lb_name)
    if lb is None:
        return _create_dual_stack_ovn_load_balancer(
            lb_name, provider,
            vip_subnet_id=vip_subnet_id,
            additional_vip_subnet_id=additional_vip_subnet_id)
    lb = octavia.get_load_balancer(lb.id)
    if _client.has_dual_stack_vips_on_load_balancer(lb):
        LOG.debug('Loadbalancer %s already has IPv4 and IPv6 VIPs. '
                  'Skipping its creation', lb.id)
        return lb
    lb_id = lb.id
    LOG.debug(
        'Existing load balancer %s (%s) does not have both IPv4 and IPv6 '
        'VIPs yet; '
        'waiting for allocation', lb_name, lb_id)
    lb = _waiters.wait_for_dual_stack_vips(lb_id)
    if lb is not None:
        return lb
    lb = octavia.get_load_balancer(lb_id)
    tobiko.fail(
        'Existing load balancer %s (%s) does not have both IPv4 and IPv6 '
        'VIPs after '
        'waiting; additional_vips=%r provisioning_status=%s'
        % (lb_name, lb_id, getattr(lb, 'additional_vips', None),
           getattr(lb, 'provisioning_status', None)))


def deploy_ipv4_lb(provider: str,
                   protocol: str,
                   protocol_port: int,
                   lb_algorithm: str,
                   servers_stacks=None):
    """Deploy a populated ipv4 LB

    :param provider: the loadbalancer provider. For example: amphora
    :param protocol: the listener & pool protocol. For example: HTTP
    :param protocol_port: the load balancer protocol port
    :param lb_algorithm: the pool load balancing protocol. For example:
        ROUND_ROBIN
    :param servers_stacks: a list of server stacks (until we remove heat
        entirely)
    :return: all Octavia resources it has created (LB, listener, and pool)
    """
    lb_name = octavia.OCTAVIA_PROVIDERS_NAMES['lb'][provider]
    lb = octavia.find_load_balancer(lb_name)
    if lb:
        LOG.debug(f'Loadbalancer {lb.id} already exists. Skipping its'
                  ' creation')
    else:
        subnet = get_external_subnet()
        if subnet is None:
            tobiko.skip_test('Replacing heat networking resources for '
                             'octavia in tobiko wasn\'t implemented yet')
        lb_kwargs = {
            'provider': provider,
            'vip_subnet_id': subnet['id'],
            'name': lb_name
        }
        lb = octavia.create_load_balancer(lb_kwargs)
        octavia.wait_for_status(object_id=lb.id)
        LOG.debug(f'Loadbalancer {lb.name} was deployed successfully '
                  f'with id {lb.id}')

    listener_name = octavia.OCTAVIA_PROVIDERS_NAMES['listener'][provider]
    listener = octavia.find_listener(listener_name)
    if listener:
        LOG.debug(f'Listener {listener.id} already exists. Skipping'
                  ' its creation')
    else:
        listener_kwargs = {
            'protocol': protocol,
            'protocol_port': protocol_port,
            'loadbalancer_id': lb.id,
            'name': listener_name
        }
        listener = octavia.create_listener(listener_kwargs)
        octavia.wait_for_status(object_id=lb.id)
        LOG.debug(f'Listener {listener.name} was deployed '
                  f'successfully with id {listener.id}')

    pool_name = octavia.OCTAVIA_PROVIDERS_NAMES['pool'][provider]
    pool = octavia.find_pool(pool_name)
    if pool:
        LOG.debug(f'Pool {pool.id} already exists. Skipping its '
                  f'creation')
    else:
        pool_kwargs = {
            'listener_id': listener.id,
            'lb_algorithm': lb_algorithm,
            'protocol': protocol,
            'name': pool_name
        }

        pool = octavia.create_pool(pool_kwargs)
        octavia.wait_for_status(object_id=lb.id)
        LOG.debug(f'Pool {pool.name} was deployed successfully with'
                  f' id {pool.id}')

    if servers_stacks:
        for idx, server_stack in enumerate(servers_stacks):
            member_name_prefix = octavia.OCTAVIA_PROVIDERS_NAMES['member'][
                provider]
            member_name = member_name_prefix + str(idx)
            member = octavia.find_member(member_name=member_name,
                                         pool=pool.id)
            if member:
                LOG.debug(f'Member {member.id} already exists. Skipping its '
                          f'creation')
            else:
                member_kwargs = {
                    'address': str(server_stack.fixed_ipv4),
                    'protocol_port': protocol_port,
                    'name': member_name,
                    'subnet_id': server_stack.network_stack.ipv4_subnet_id,
                    'pool': pool.id
                }

                member = octavia.create_member(member_kwargs)
                octavia.wait_for_status(object_id=lb.id)
                LOG.debug(f'Member {member.name} was deployed successfully '
                          f'with id {member.id}')

    return lb, listener, pool


def deploy_hm(provider: str,
              name: str,
              pool_id: str,
              delay: int = 3,
              hm_timeout: int = 3,
              hm_type: str = _constants.PROTOCOL_TCP,
              max_retries: int = 2):
    """Deploy a health monitor and attach it to the pool

    :param provider: the loadbalancer provider. For example: amphora
    :param name: the health monitor name. For example: ovn health monitor
    :param pool_id: the id of the pool to attach the hm to.
    :param delay: time, in seconds, between sending probes to members
    :param timeout: maximum consecutive health probe tries
    :param type:type of probe sent to verify the member state.
    :param max_retries: a list of server stacks (until we remove heat
    :return: all Octavia resources it has created (LB, listener, and pool)
    """
    if pool_id is not None:
        hm_name = octavia.OCTAVIA_PROVIDERS_NAMES['healthmonitor'][provider]

        health_monitor_kwargs = {
            'name': hm_name,
            'pool_id': pool_id,
            'delay': delay,
            'timeout': hm_timeout,
            'max_retries': max_retries,
            'type': hm_type,
        }
        hm = octavia.find_health_monitor(name)
        if hm:
            if pool_id in [pool['id'] for pool in hm.pools]:
                LOG.debug(f'health_monitor {hm.name}: {hm.id} exists.')
                return hm
            else:
                err_message = f'health_mointor {hm.name} used in another pool'
                LOG.error(err_message)
                tobiko.fail(err_message)
        else:
            hm = octavia.create_health_monitor(health_monitor_kwargs)
            return hm
    else:
        LOG.error(f"Cannot deploy health monitor '{name}': pool_id is None")
        return None


@tobiko.interworker_synched('deploy_ipv4_amphora_lb')
def deploy_ipv4_amphora_lb(protocol: str = _constants.PROTOCOL_HTTP,
                           protocol_port: int = 80,
                           lb_algorithm: str = (
                                   _constants.LB_ALGORITHM_ROUND_ROBIN),
                           servers_stacks=None):
    """Deploy a populated ipv4 amphora provider LB with HTTP resources

    This deployer method deploys the following resources:
        * An IPv4 amphora provider LB
        * An HTTP listener
        * An HTTP pool with Round Robin LB algorithm
        * Octavia members (a member per each nova vm it receives from the
            caller)

    :param protocol: the listener & pool protocol. For example: HTTP
    :param protocol_port: the load balancer protocol port
    :param lb_algorithm: the pool load balancing protocol. For example:
        ROUND_ROBIN
    :param servers_stacks: a list of server stacks (until we remove heat
        entirely)
    :return: all Octavia resources it has created (LB, listener, and pool)
    """
    return deploy_ipv4_lb(provider=octavia.AMPHORA_PROVIDER,
                          protocol=protocol,
                          protocol_port=protocol_port,
                          lb_algorithm=lb_algorithm,
                          servers_stacks=servers_stacks)


@tobiko.interworker_synched('deploy_ipv4_ovn_lb')
def deploy_ipv4_ovn_lb(protocol: str = _constants.PROTOCOL_TCP,
                       protocol_port: int = 80,
                       lb_algorithm: str = (
                               _constants.LB_ALGORITHM_SOURCE_IP_PORT),
                       servers_stacks=None):
    """Deploy a populated ipv4 OVN provider LB with TCP resources

    This deployer method deploys the following resources:
        * An IPv4 ovn provider LB
        * An TCP listener
        * An TCP pool with Source Ip Port LB algorithm
        * Octavia members (a member per each nova vm it receives from the
            caller)

    :param protocol: the listener & pool protocol. For example: TCP
    :param protocol_port: the load balancer protocol port
    :param lb_algorithm: the pool load balancing protocol. For example:
        SOURCE_IP_PORT
    :param servers_stacks: a list of server stacks (until we remove heat
        entirely)
    :return: all Octavia resources it has created (LB, listener, and pool)
    """
    return deploy_ipv4_lb(provider=octavia.OVN_PROVIDER,
                          protocol=protocol,
                          protocol_port=protocol_port,
                          lb_algorithm=lb_algorithm,
                          servers_stacks=servers_stacks)


def deploy_dual_stack_lb(
        provider: str,
        vip_subnet_id: str,
        additional_vip_subnet_id: str,
        protocol: str,
        protocol_port: int,
        lb_algorithm: str,
        ipv6_members: bool,
        servers_stacks=None):
    """Deploy an LB of the given provider with one IPv4 and one IPv6 VIP.

    The primary and additional VIP can use either address family, as long as
    the load balancer has one IPv4 VIP and one IPv6 VIP. Adds both IPv4 and
    IPv6 members for each server stack so VIP traffic routes to members using
    the same address family. OVN requires VIP and member addresses to be the
    same address family.

    The VIPs are allocated on the given subnets, which are expected to be
    the IPv4 and IPv6 subnets of a dual-stack tenant network (see
    :func:`has_dual_stack_tenant_network`), so the LB does not depend on the
    external (provider) network being dual-stack.

    Reuses an existing load balancer when it already has both address
    families allocated, or waits for both VIPs on an existing LB. The
    dual-stack traffic test also waits after deploy.

    :param provider: the loadbalancer provider: amphora or ovn
    :param ipv6_members: also add an IPv6 member for each server stack. OVN
        needs it, as VIP and member must be the same address family.
        Amphora pools can mix address families, so there it is better to add
        only IPv4 members: with IPv4 and IPv6 members for the same server in
        one pool, ROUND_ROBIN can send consecutive requests to the same
        server and the traffic check would fail.
    :param vip_subnet_id: subnet for the primary VIP
    :param additional_vip_subnet_id: subnet for the additional VIP; the two
        subnets must provide one IPv4 and one IPv6 VIP
    :returns: ``(load_balancer, listener, pool)`` with refreshed LB including
        allocated ``additional_vips``.
    """
    names = _constants.OCTAVIA_DUAL_STACK_NAMES[provider]
    lb_name = names['lb']
    listener_name = names['listener']
    pool_name = names['pool']
    member_prefix = names['member']
    member_v6_prefix = names['member_v6']

    lb = ensure_dual_stack_ovn_load_balancer(
        lb_name, provider,
        vip_subnet_id=vip_subnet_id,
        additional_vip_subnet_id=additional_vip_subnet_id)

    listener = octavia.find_listener(listener_name)
    if listener:
        LOG.debug('Listener %s already exists. Skipping its creation',
                  listener.id)
    else:
        listener_kwargs = {
            'protocol': protocol,
            'protocol_port': protocol_port,
            'loadbalancer_id': lb.id,
            'name': listener_name,
        }
        listener = octavia.create_listener(listener_kwargs)
        octavia.wait_for_status(object_id=lb.id)
        LOG.debug('Listener %s was deployed successfully with id %s',
                  listener.name, listener.id)

    pool = octavia.find_pool(pool_name)
    if pool:
        LOG.debug('Pool %s already exists. Skipping its creation', pool.id)
    else:
        pool_kwargs = {
            'listener_id': listener.id,
            'lb_algorithm': lb_algorithm,
            'protocol': protocol,
            'name': pool_name,
        }
        pool = octavia.create_pool(pool_kwargs)
        octavia.wait_for_status(object_id=lb.id)
        LOG.debug('Pool %s was deployed successfully with id %s',
                  pool.name, pool.id)

    if servers_stacks:
        for idx, server_stack in enumerate(servers_stacks):
            member_name = member_prefix + str(idx)
            member = octavia.find_member(member_name=member_name,
                                         pool=pool.id)
            if member:
                LOG.debug('Member %s already exists. Skipping its creation',
                          member.id)
            else:
                member_kwargs = {
                    'address': str(server_stack.fixed_ipv4),
                    'protocol_port': protocol_port,
                    'name': member_name,
                    'subnet_id': server_stack.network_stack.ipv4_subnet_id,
                    'pool': pool.id,
                }
                member = octavia.create_member(member_kwargs)
                octavia.wait_for_status(object_id=lb.id)
                LOG.debug('Member %s was deployed successfully with id %s',
                          member.name, member.id)

            if not ipv6_members:
                continue

            member_v6_name = member_v6_prefix + str(idx)
            member_v6 = octavia.find_member(member_name=member_v6_name,
                                            pool=pool.id)
            if member_v6:
                LOG.debug('IPv6 member %s already exists. Skipping its '
                          'creation', member_v6.id)
            else:
                member_v6_kwargs = {
                    'address': str(server_stack.fixed_ipv6),
                    'protocol_port': protocol_port,
                    'name': member_v6_name,
                    'subnet_id': server_stack.network_stack.ipv6_subnet_id,
                    'pool': pool.id,
                }
                member_v6 = octavia.create_member(member_v6_kwargs)
                octavia.wait_for_status(object_id=lb.id)
                LOG.debug('IPv6 member %s was deployed successfully with '
                          'id %s', member_v6.name, member_v6.id)

    refreshed = _waiters.wait_for_dual_stack_vips(lb.id)
    if refreshed is None:
        tobiko.fail(
            'Octavia %s did not allocate both IPv4 and IPv6 VIPs on load '
            'balancer %s (id=%s)' % (provider, lb_name, lb.id))
    lb = refreshed
    return lb, listener, pool


@tobiko.interworker_synched('deploy_dual_stack_ovn_lb')
def deploy_dual_stack_ovn_lb(
        vip_subnet_id: str,
        additional_vip_subnet_id: str,
        protocol: str = _constants.PROTOCOL_TCP,
        protocol_port: int = 80,
        lb_algorithm: str = _constants.LB_ALGORITHM_SOURCE_IP_PORT,
        servers_stacks=None):
    """Deploy an OVN provider LB with one IPv4 and one IPv6 VIP."""
    return deploy_dual_stack_lb(
        provider=octavia.OVN_PROVIDER,
        vip_subnet_id=vip_subnet_id,
        additional_vip_subnet_id=additional_vip_subnet_id,
        protocol=protocol,
        protocol_port=protocol_port,
        lb_algorithm=lb_algorithm,
        ipv6_members=True,
        servers_stacks=servers_stacks)


@tobiko.interworker_synched('deploy_dual_stack_amphora_lb')
def deploy_dual_stack_amphora_lb(
        vip_subnet_id: str,
        additional_vip_subnet_id: str,
        protocol: str = _constants.PROTOCOL_HTTP,
        protocol_port: int = 80,
        lb_algorithm: str = _constants.LB_ALGORITHM_ROUND_ROBIN,
        servers_stacks=None):
    """Deploy an amphora provider LB with one IPv4 and one IPv6 VIP.

    Only IPv4 members are added (amphora can balance IPv6 VIP traffic to
    IPv4 members), so ROUND_ROBIN alternates strictly between servers.
    """
    return deploy_dual_stack_lb(
        provider=octavia.AMPHORA_PROVIDER,
        vip_subnet_id=vip_subnet_id,
        additional_vip_subnet_id=additional_vip_subnet_id,
        protocol=protocol,
        protocol_port=protocol_port,
        lb_algorithm=lb_algorithm,
        ipv6_members=False,
        servers_stacks=servers_stacks)
