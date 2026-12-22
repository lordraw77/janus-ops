//go:build !windows

package collect

import (
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

// skipDisk filters pseudo devices out of /sys/block.
func skipDisk(name string) bool {
	for _, prefix := range []string{"loop", "ram", "zram", "sr", "fd", "nbd"} {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	return false
}

func (c *Collector) diskMetrics(p *points, elapsed float64, first bool) {
	lines, err := readLines(c.path("diskstats"))
	if err != nil {
		return
	}
	now := map[string]diskCounters{}
	for _, f := range lines {
		if len(f) < 14 {
			continue
		}
		name := f[2]
		if skipDisk(name) {
			continue
		}
		// whole devices only: partitions are not directories of /sys/block
		if _, err := os.Stat(filepath.Join(c.Sys, "block", name)); err != nil {
			continue
		}
		now[name] = diskCounters{
			readSectors:  parseU(f[5]),
			writeSectors: parseU(f[9]),
			ioMs:         parseU(f[12]),
		}
	}
	before := c.disks
	c.disks = now
	if first || elapsed <= 0 {
		return
	}
	for name, n := range now {
		b, ok := before[name]
		if !ok {
			continue
		}
		// diskstats sectors are always 512 bytes, whatever the device's sector size
		p.add("disk.read_bytes_ps", round(delta(n.readSectors, b.readSectors)*512/elapsed), "device", name)
		p.add("disk.write_bytes_ps", round(delta(n.writeSectors, b.writeSectors)*512/elapsed), "device", name)
		util := delta(n.ioMs, b.ioMs) / (elapsed * 1000) * 100
		if util > 100 {
			util = 100
		}
		p.add("disk.util_pct", round(util), "device", name)
	}
}

// Local, block-backed file systems. Network file systems are handled by volumeMetrics: statfs can
// hang on them.
var realFS = map[string]bool{
	"ext2": true, "ext3": true, "ext4": true, "xfs": true, "btrfs": true, "zfs": true,
	"vfat": true, "exfat": true, "f2fs": true, "jfs": true, "reiserfs": true, "ntfs": true,
	"ntfs3": true, "bcachefs": true,
}

// External volumes: what another machine or device serves. They are reported as mount.up even
// when /etc/fstab does not list them.
var networkFS = map[string]bool{
	"nfs": true, "nfs4": true, "cifs": true, "smb3": true, "ceph": true, "glusterfs": true,
	"fuse.glusterfs": true, "fuse.sshfs": true, "fuse.rclone": true, "davfs": true,
	"lustre": true, "beegfs": true, "9p": true, "virtiofs": true,
}

// fstab entries that are not volumes.
var pseudoFS = map[string]bool{
	"swap": true, "proc": true, "sysfs": true, "tmpfs": true, "devtmpfs": true, "devpts": true,
	"debugfs": true, "securityfs": true, "cgroup": true, "cgroup2": true, "hugetlbfs": true,
	"mqueue": true,
}

// How long a network file system has to answer statfs before it counts as down.
var statfsTimeout = 2 * time.Second

// systemMount tells the mount points that are no one's volume: the system's own disks, and what
// container runtimes and sessions mount and drop.
func systemMount(point string) bool {
	if point == "/" || point == "/boot" || strings.HasPrefix(point, "/boot/") {
		return true
	}
	for _, p := range []string{"/proc/", "/sys/", "/dev/", "/run/", "/var/lib/docker/", "/var/lib/kubelet/", "/var/lib/containers/"} {
		if strings.HasPrefix(point, p) {
			return true
		}
	}
	return false
}

// expectedMounts lists the volumes /etc/fstab says must be mounted (noauto ones are mounted only
// on request, unless systemd mounts them on first access).
func (c *Collector) expectedMounts() []string {
	lines, err := readLines(filepath.Join(c.Root, "etc", "fstab"))
	if err != nil {
		return nil
	}
	var out []string
	for _, f := range lines {
		if len(f) < 3 || strings.HasPrefix(f[0], "#") || pseudoFS[f[2]] {
			continue
		}
		options := ""
		if len(f) > 3 {
			options = "," + f[3] + ","
		}
		if strings.Contains(options, ",noauto,") && !strings.Contains(options, ",x-systemd.automount,") {
			continue
		}
		point := unescapeMount(f[1])
		if !strings.HasPrefix(point, "/") {
			continue
		}
		if point = filepath.Clean(point); !systemMount(point) {
			out = append(out, point)
		}
	}
	return out
}

// mounted maps every mount point to its file system type; a real one hides the autofs below it.
func (c *Collector) mounted() (map[string]string, error) {
	lines, err := readLines(c.path("self", "mountinfo"))
	if err != nil {
		return nil, err
	}
	out := map[string]string{}
	for _, f := range lines {
		for i, v := range f {
			if v != "-" || i < 5 || i+1 >= len(f) {
				continue
			}
			point := unescapeMount(f[4])
			if f[i+1] != "autofs" || out[point] == "" {
				out[point] = f[i+1]
			}
			break
		}
	}
	return out, nil
}

// statAll statfs's network mounts without letting a dead server stop the sample: a call that does
// not return in time is left running, and is not started again until it does.
func (c *Collector) statAll(points []string) map[string]FSStat {
	if c.pending == nil {
		c.pending = map[string]chan statfsResult{}
	}
	for _, point := range points {
		if _, busy := c.pending[point]; busy {
			continue
		}
		ch := make(chan statfsResult, 1)
		c.pending[point] = ch
		go func(statfs func(string) (FSStat, error), point string) {
			st, err := statfs(point)
			ch <- statfsResult{st, err}
		}(c.FS, point)
	}
	out := map[string]FSStat{}
	deadline := time.After(statfsTimeout)
	expired := false
	for _, point := range points {
		var r statfsResult
		if expired {
			select {
			case r = <-c.pending[point]:
			default:
				continue
			}
		} else {
			select {
			case r = <-c.pending[point]:
			case <-deadline:
				expired = true
				continue
			}
		}
		delete(c.pending, point)
		if r.err == nil {
			out[point] = r.st
		}
	}
	return out
}

// volumeMetrics reports mount.up for each external volume (1 = mounted and answering), and the
// use of the network ones; local file systems are measured by fsMetrics.
func (c *Collector) volumeMetrics(p *points) {
	mounted, err := c.mounted()
	if err != nil {
		return
	}
	volumes := map[string]bool{}
	for _, point := range c.expectedMounts() {
		volumes[point] = true
	}
	for point, fsType := range mounted {
		if networkFS[fsType] && !systemMount(point) {
			volumes[point] = true
		}
	}
	var network []string
	for point := range volumes {
		if networkFS[mounted[point]] {
			network = append(network, point)
		}
	}
	sort.Strings(network)
	stats := c.statAll(network)
	for point := range volumes {
		up := 0.0
		st, answered := stats[point]
		if fsType, ok := mounted[point]; ok && (answered || !networkFS[fsType]) {
			up = 1
		}
		p.add("mount.up", up, "mount", point)
		if answered && st.Size > 0 {
			fsUsage(p, point, st)
		}
	}
}

// unescapeMount decodes the octal escapes of mountinfo (\040 = space).
func unescapeMount(s string) string {
	if !strings.Contains(s, `\`) {
		return s
	}
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == '\\' && i+3 < len(s) {
			if v, err := strconv.ParseUint(s[i+1:i+4], 8, 8); err == nil {
				b.WriteByte(byte(v))
				i += 3
				continue
			}
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

// Mounts lists real file systems, one per source device (bind mounts collapse to the
// shortest mount point).
func (c *Collector) Mounts() ([]Mount, error) {
	lines, err := readLines(c.path("self", "mountinfo"))
	if err != nil {
		return nil, err
	}
	bySource := map[string]Mount{}
	var order []string
	for _, f := range lines {
		sep := -1
		for i, v := range f {
			if v == "-" {
				sep = i
				break
			}
		}
		if sep < 0 || len(f) < 5 || sep+2 >= len(f) {
			continue
		}
		m := Mount{Point: unescapeMount(f[4]), FSType: f[sep+1], Source: f[sep+2]}
		if !realFS[m.FSType] {
			continue
		}
		key := m.Source + "|" + f[2] // device id: btrfs subvolumes share a source
		if prev, ok := bySource[key]; ok {
			if len(m.Point) < len(prev.Point) {
				bySource[key] = m
			}
			continue
		}
		bySource[key] = m
		order = append(order, key)
	}
	out := make([]Mount, 0, len(order))
	for _, k := range order {
		out = append(out, bySource[k])
	}
	return out, nil
}

func (c *Collector) fsMetrics(p *points) {
	mounts, err := c.Mounts()
	if err != nil {
		return
	}
	for _, m := range mounts {
		st, err := c.FS(m.Point)
		if err != nil || st.Size == 0 {
			continue
		}
		fsUsage(p, m.Point, st)
	}
}

func fsUsage(p *points, point string, st FSStat) {
	used := float64(st.Size - st.Free)
	// like df: space reserved for root counts as neither used nor available
	p.add("fs.used_pct", pct(used, used+float64(st.Avail)), "mount", point)
	p.add("fs.free_bytes", float64(st.Avail), "mount", point)
	p.add("fs.size_bytes", float64(st.Size), "mount", point)
	if st.Files > 0 {
		p.add("fs.inodes_used_pct", pct(float64(st.Files-st.FilesFree), float64(st.Files)), "mount", point)
	}
}

// Per-container and per-VM plumbing (Docker, Kubernetes CNIs, Proxmox firewall bridges):
// many short-lived interfaces with no meaning of their own.
var virtualIfacePrefixes = []string{"veth", "br-", "cali", "flannel", "cni", "tap", "fwbr", "fwpr", "fwln"}

func skipIface(name string) bool {
	if name == "lo" {
		return true
	}
	for _, p := range virtualIfacePrefixes {
		if strings.HasPrefix(name, p) {
			return true
		}
	}
	return false
}

func (c *Collector) netMetrics(p *points, elapsed float64, first bool) {
	lines, err := readLines(c.path("net", "dev"))
	if err != nil {
		return
	}
	now := map[string]netCounters{}
	for _, f := range lines {
		// "eth0: 123 ..." but also "eth0:123" when the counter is wider than the column
		name, rest, ok := strings.Cut(strings.Join(f, " "), ":")
		if !ok {
			continue // header lines
		}
		v := strings.Fields(rest)
		if len(v) < 9 || skipIface(name) {
			continue
		}
		now[name] = netCounters{rx: parseU(v[0]), tx: parseU(v[8])}
	}
	before := c.nets
	c.nets = now
	if first || elapsed <= 0 {
		return
	}
	for name, n := range now {
		b, ok := before[name]
		if !ok {
			continue
		}
		p.add("net.rx_bytes_ps", round(delta(n.rx, b.rx)/elapsed), "iface", name)
		p.add("net.tx_bytes_ps", round(delta(n.tx, b.tx)/elapsed), "iface", name)
	}
}
