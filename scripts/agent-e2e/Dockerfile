# A virtual host for the agent bootstrap test (AC-04): systemd as PID 1, sshd, a non-root user
# with passwordless sudo. One file for Debian-like and Rocky-like images.
#   docker build --platform linux/arm64 --build-arg BASE=rockylinux:9 -t janus-e2e-rocky-arm64 .
ARG BASE=debian:13
FROM ${BASE}
RUN if command -v apt-get >/dev/null; then \
      apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        systemd systemd-sysv openssh-server sudo ca-certificates && rm -rf /var/lib/apt/lists/*; \
    else \
      dnf install -y systemd openssh-server sudo && dnf clean all; \
    fi
RUN useradd -m ops && echo 'ops ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/ops \
 && ssh-keygen -A && mkdir -p /run/sshd /home/ops/.ssh \
 && (systemctl enable ssh 2>/dev/null || systemctl enable sshd)
COPY authorized_keys /home/ops/.ssh/authorized_keys
RUN chown -R ops:ops /home/ops/.ssh && chmod 700 /home/ops/.ssh && chmod 600 /home/ops/.ssh/authorized_keys
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
