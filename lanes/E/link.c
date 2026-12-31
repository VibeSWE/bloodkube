// Linux rtnetlink provider. All links start down. Only the disposable node
// and its two children participate, with no uplink, default route or NAT.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/rtnetlink.h>
#include <linux/fib_rules.h>
#include <linux/nsfs.h>
#include <sys/ioctl.h>
#include <linux/veth.h>
#include <net/if.h>
#include <sched.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

struct message {
    struct nlmsghdr h;
    union { struct ifinfomsg link; struct ifaddrmsg addr; struct rtmsg route; struct fib_rule_hdr rule; } u;
    char attrs[512];
};

static struct rtattr *attr(struct message *m, int type, const void *data, size_t n) {
    unsigned pos = NLMSG_ALIGN(m->h.nlmsg_len);
    struct rtattr *a = (void *)((char *)m + pos);
    a->rta_type = type;
    a->rta_len = RTA_LENGTH(n);
    if (n) memcpy(RTA_DATA(a), data, n);
    m->h.nlmsg_len = pos + RTA_ALIGN(a->rta_len);
    return a;
}

static int submit(struct message *m) {
    int s = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_ROUTE);
    if (s < 0) return -1;
    m->h.nlmsg_flags |= NLM_F_REQUEST | NLM_F_ACK;
    struct sockaddr_nl kernel = {.nl_family = AF_NETLINK};
    int ok = sendto(s, m, m->h.nlmsg_len, 0, (void *)&kernel, sizeof kernel);
    struct { struct nlmsghdr h; struct nlmsgerr ack; } result;
    if (ok >= 0) {
        ok = -1;
        if (recv(s, &result, sizeof result, 0) >= (ssize_t)sizeof result &&
            result.h.nlmsg_type == NLMSG_ERROR) {
            errno = -result.ack.error;
            if (!errno) ok = 0;
        }
    }
    if (ok) perror("rtnetlink");
    close(s);
    return ok;
}

static int pair(const char *name, int ns) {
    struct message m = {.h = {NLMSG_LENGTH(sizeof(struct ifinfomsg)), RTM_NEWLINK,
                             NLM_F_CREATE | NLM_F_EXCL}};
    attr(&m, IFLA_IFNAME, name, strlen(name)+1);
    struct rtattr *info = attr(&m, IFLA_LINKINFO, NULL, 0);
    attr(&m, IFLA_INFO_KIND, "veth", 5);
    struct rtattr *data = attr(&m, IFLA_INFO_DATA, NULL, 0);
    struct ifinfomsg peer = {0};
    struct rtattr *other = attr(&m, VETH_INFO_PEER, &peer, sizeof peer);
    attr(&m, IFLA_IFNAME, "eth0", 5);
    attr(&m, IFLA_NET_NS_FD, &ns, sizeof ns);
    char *end = (char *)&m + m.h.nlmsg_len;
    other->rta_len = end - (char *)other;
    data->rta_len = end - (char *)data;
    info->rta_len = end - (char *)info;
    return submit(&m);
}

static int link_op(int index, int op) {
    if (!index) return -1;
    struct message m = {.h = {NLMSG_LENGTH(sizeof(struct ifinfomsg)), op},
                        .u.link = {.ifi_index=index, .ifi_flags=IFF_UP, .ifi_change=IFF_UP}};
    return submit(&m);
}

static int assign(int index, uint32_t ip, int op) {
    struct message m = {.h = {NLMSG_LENGTH(sizeof(struct ifaddrmsg)), op,
                              op == RTM_NEWADDR ? NLM_F_CREATE | NLM_F_EXCL : 0},
                        .u.addr = {.ifa_family=AF_INET, .ifa_prefixlen=32, .ifa_index=index}};
    attr(&m, IFA_LOCAL, &ip, sizeof ip);
    return submit(&m);
}

#define NODE 0x0a0000feU
#define VIP 0x0a600001U
#define POD(i) (0x0a000000U + (i))

static int route(int index, uint32_t dest, uint32_t gateway) {
    struct message m = {.h = {NLMSG_LENGTH(sizeof(struct rtmsg)), RTM_NEWROUTE,
                              NLM_F_CREATE | NLM_F_EXCL},
                        .u.route = {.rtm_family=AF_INET, .rtm_dst_len=32,
                           .rtm_table=RT_TABLE_MAIN, .rtm_protocol=RTPROT_STATIC,
                           .rtm_scope=gateway ? RT_SCOPE_UNIVERSE : RT_SCOPE_LINK,
                           .rtm_type=RTN_UNICAST}};
    dest = htonl(dest);
    attr(&m, RTA_DST, &dest, 4);
    attr(&m, RTA_OIF, &index, 4);
    if (gateway) {
        gateway = htonl(gateway);
        attr(&m, RTA_GATEWAY, &gateway, 4);
    } else if (dest != htonl(NODE)) {
        uint32_t source = htonl(NODE);
        attr(&m, RTA_PREFSRC, &source, 4);
    }
    return submit(&m);
}

// Synthetic local policy: prohibit TCP to the workload's private port.
// Installed before any veth exists. No firewall, NAT or host namespace access.
static int policy(int op) {
    struct message m = {.h = {NLMSG_LENGTH(sizeof(struct fib_rule_hdr)), op,
                              op == RTM_NEWRULE ? NLM_F_CREATE | NLM_F_EXCL : 0},
                        .u.rule = {.family=AF_INET, .dst_len=32, .action=FR_ACT_PROHIBIT}};
    uint32_t dst = htonl(POD(1)), pref = 100;
    uint8_t proto = IPPROTO_TCP;
    struct fib_rule_port_range ports = {8082, 8082};
    attr(&m, FRA_PRIORITY, &pref, sizeof pref);
    attr(&m, FRA_DST, &dst, sizeof dst);
    attr(&m, FRA_IP_PROTO, &proto, sizeof proto);
    attr(&m, FRA_DPORT_RANGE, &ports, sizeof ports);
    return submit(&m);
}

static int setting(const char *path, char value) {
    int fd = open(path, O_WRONLY);
    if (fd < 0) return -1;
    int ok = write(fd, &value, 1) == 1;
    close(fd);
    return !ok;
}

// Refuse inherited host networking, even when invoked in a new user namespace.
static int owned_netns(int fd) {
    int owner = ioctl(fd, NS_GET_USERNS);
    if (owner < 0) return 0;
    struct stat current, parent;
    int ok = !stat("/proc/self/ns/user", &current) && !fstat(owner, &parent) &&
             current.st_dev == parent.st_dev && current.st_ino == parent.st_ino;
    close(owner);
    return ok;
}

// Require a single mapped unprivileged user and a fresh loopback-only node.
int e_node(int start) {
    int lo = if_nametoindex("lo");
    FILE *map = fopen("/proc/self/uid_map", "r");
    unsigned a, b, n, extra;
    if (!map) return -1;
    int fields = fscanf(map, "%u%u%u%u", &a, &b, &n, &extra);
    fclose(map);
    if (fields != 3 || a || !b || n != 1 || !lo) return -1;
    int ns = open("/proc/self/ns/net", O_RDONLY | O_CLOEXEC);
    if (ns < 0) return -1;
    int owned = owned_netns(ns);
    close(ns);
    if (!owned) return -1;
    if (!start) return policy(RTM_DELRULE) || assign(lo, htonl(VIP), RTM_DELADDR) ||
                       assign(lo, htonl(NODE), RTM_DELADDR);
    struct if_nameindex *interfaces = if_nameindex();
    if (!interfaces) return -1;
    int alone = interfaces[0].if_index == (unsigned)lo && !interfaces[1].if_index;
    if_freenameindex(interfaces);
    if (!alone) return -1;
    // Strict reverse path filtering binds each source /32 to its veth.
    return policy(RTM_NEWRULE) || setting("/proc/sys/net/ipv4/ip_forward", '1') ||
           setting("/proc/sys/net/ipv4/conf/all/arp_ignore", '0') ||
           setting("/proc/sys/net/ipv4/conf/default/arp_ignore", '0') ||
           setting("/proc/sys/net/ipv4/conf/all/rp_filter", '1') ||
           setting("/proc/sys/net/ipv4/conf/default/rp_filter", '1') ||
           setting("/proc/sys/net/ipv4/conf/all/send_redirects", '0') ||
           setting("/proc/sys/net/ipv4/conf/default/send_redirects", '0') ||
           link_op(lo, RTM_NEWLINK) || assign(lo, htonl(NODE), RTM_NEWADDR) ||
           assign(lo, htonl(VIP), RTM_NEWADDR);
}

static int sandbox(int ns, int slot) {
    if (setns(ns, CLONE_NEWNET)) return -1;
    int eth = if_nametoindex("eth0");
    return !eth || link_op(if_nametoindex("lo"), RTM_NEWLINK) ||
           assign(eth, htonl(POD(slot)), RTM_NEWADDR) ||
           link_op(eth, RTM_NEWLINK) || route(eth, NODE, 0) ||
           route(eth, VIP, NODE) || route(eth, POD(3-slot), NODE);
}

int e_link(int slot, int pid) {
    if (slot < 1 || slot > 2) return -1;
    char name[16], path[64];
    snprintf(name, sizeof name, "bke%d", slot);
    if (!pid) {
        // Peer namespace teardown can win the race with an explicit release.
        // Only an absent interface is equivalent to a successful deletion.
        unsigned index = if_nametoindex(name);
        if (!index) return errno == ENODEV ? 0 : -1;
        if (!link_op(index, RTM_DELLINK)) return 0;
        return !if_nametoindex(name) && errno == ENODEV ? 0 : -1;
    }
    snprintf(path, sizeof path, "/proc/%d/ns/net", pid);
    int ns = open(path, O_RDONLY | O_CLOEXEC);
    if (ns < 0) return -1;
    struct stat self, peer;
    if (stat("/proc/self/ns/net", &self) || fstat(ns, &peer) ||
        self.st_ino == peer.st_ino || !owned_netns(ns) || pair(name, ns)) {
        close(ns);
        return -1;
    }
    int index = if_nametoindex(name);
    pid_t child = fork();
    if (!child) _exit(sandbox(ns, slot) != 0);
    close(ns);
    int status;
    if (child < 0 || waitpid(child, &status, 0) != child || status ||
        link_op(index, RTM_NEWLINK) || route(index, POD(slot), 0)) {
        link_op(index, RTM_DELLINK);
        return -1;
    }
    return 0;
}
