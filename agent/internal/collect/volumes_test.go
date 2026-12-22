//go:build !windows

package collect

import (
	"testing"
	"time"
)

func TestVolumes(t *testing.T) {
	h := newFakeHost(t)
	h.write("etc/fstab", "# comment\n"+
		"UUID=1 / ext4 defaults 0 1\n"+
		"UUID=2 /boot ext4 defaults 0 2\n"+
		"UUID=3 none swap sw 0 0\n"+
		"srv:/a /mnt/nas/ nfs4 defaults 0 0\n"+
		"srv:/b /mnt/missing nfs defaults 0 0\n"+
		"//srv/c /mnt/dead cifs defaults 0 0\n"+
		"/dev/sdb1 /mnt/my\\040usb ext4 defaults 0 2\n"+
		"/dev/sdc1 /mnt/manual ext4 noauto 0 0\n"+
		"srv:/d /mnt/lazy nfs noauto,x-systemd.automount 0 0\n")
	h.write("proc/self/mountinfo", ""+
		"22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"+
		"30 22 0:41 / /mnt/nas rw - nfs4 srv:/a rw\n"+
		"31 22 0:42 / /mnt/dead rw - cifs //srv/c rw\n"+
		"32 22 8:17 / /mnt/my\\040usb rw - ext4 /dev/sdb1 rw\n"+
		"33 22 0:43 / /mnt/lazy rw - autofs systemd-1 rw\n"+
		"34 22 0:44 / /mnt/manualshare rw - cifs //srv/e rw\n")
	old := statfsTimeout
	statfsTimeout = 50 * time.Millisecond
	release := make(chan struct{})
	t.Cleanup(func() { statfsTimeout = old; close(release) })
	c := &Collector{Proc: h.proc, Sys: h.sys, Root: h.proc + "/..", FS: func(point string) (FSStat, error) {
		if point == "/mnt/dead" {
			<-release
		}
		return FSStat{Size: 100, Free: 40, Avail: 40}, nil
	}}

	for range 2 { // the hung call is not started twice
		p := &points{}
		c.volumeMetrics(p)
		got := map[string]float64{}
		for _, pt := range p.list {
			got[pt.N+"{"+pt.L["mount"]+"}"] = pt.V
		}
		want := map[string]float64{
			"mount.up{/mnt/nas}": 1, "mount.up{/mnt/missing}": 0, "mount.up{/mnt/dead}": 0,
			"mount.up{/mnt/my usb}": 1, "mount.up{/mnt/lazy}": 1, "mount.up{/mnt/manualshare}": 1,
			"fs.used_pct{/mnt/nas}": 60, "fs.used_pct{/mnt/manualshare}": 60,
		}
		for k, v := range want {
			if actual, ok := got[k]; !ok || actual != v {
				t.Errorf("%s = %v (present %v), want %v", k, actual, ok, v)
			}
		}
		for _, k := range []string{"mount.up{/}", "mount.up{/boot}", "mount.up{/mnt/manual}", "fs.used_pct{/mnt/dead}"} {
			if _, ok := got[k]; ok {
				t.Errorf("%s must not be reported", k)
			}
		}
	}
	if len(c.pending) != 1 {
		t.Errorf("pending = %d, want the one hung mount", len(c.pending))
	}
}
