# A loopback Reticulum peer for the tests: a TCP server node with an LXMF address that answers every message with "echo: ...".
import os, struct, sys, time
import RNS, LXMF
from RNS.vendor import umsgpack

d, port = sys.argv[1], int(sys.argv[2])
os.makedirs(d, exist_ok=True)
open(os.path.join(d, "config"), "w").write("""[reticulum]
  enable_transport = True
  share_instance = No
[logging]
  loglevel = 2
[interfaces]
  [[Listen]]
    type = TCPServerInterface
    enabled = yes
    listen_ip = 127.0.0.1
    listen_port = %d
""" % port)
RNS.Reticulum(configdir=d, loglevel=2)
ident = RNS.Identity()
router = LXMF.LXMRouter(identity=ident, storagepath=os.path.join(d, "lxmf"))
dest = router.register_delivery_identity(ident, display_name="Echo peer")


def got(m):
    ident = None
    for _ in range(60):                           # the sender's announce may still be on its way
        ident = RNS.Identity.recall(m.source_hash)
        if ident is not None:
            break
        time.sleep(0.5)
    src = RNS.Destination(ident, RNS.Destination.OUT, RNS.Destination.SINGLE, "lxmf", "delivery")
    if any(isinstance(c, dict) and 0x01 in c for c in (m.fields or {}).get(LXMF.FIELD_COMMANDS) or []):
        # a location request, answered the way Sideband does: telemetry with a location sensor, no text
        loc = [struct.pack("!i", 44260000), struct.pack("!i", -72580000), struct.pack("!i", 25000), struct.pack("!I", 0),
               struct.pack("!i", 0), struct.pack("!H", 500), int(time.time())]
        tel = umsgpack.packb({0x01: int(time.time()), 0x02: loc})
        router.handle_outbound(LXMF.LXMessage(src, dest, "", "", desired_method=LXMF.LXMessage.DIRECT, fields={LXMF.FIELD_TELEMETRY: tel}))
        return
    files = (m.fields or {}).get(LXMF.FIELD_FILE_ATTACHMENTS)                 # a file sent to the peer comes back, name and all
    router.handle_outbound(LXMF.LXMessage(src, dest, "echo: " + m.content.decode(), "", desired_method=LXMF.LXMessage.DIRECT,
                                          fields={LXMF.FIELD_FILE_ATTACHMENTS: files} if files else None))


router.register_delivery_callback(got)

# the peer also serves two pages and a file, the way a Nomad Network node does
pages = RNS.Destination(ident, RNS.Destination.IN, RNS.Destination.SINGLE, "nomadnetwork", "node")
pages.register_request_handler("/page/index.mu", response_generator=lambda path, data, request_id, link_id, remote_identity, requested_at: b">Welcome\nA test page. `[More`:/page/more.mu]\n", allow=RNS.Destination.ALLOW_ALL)
pages.register_request_handler("/page/more.mu", response_generator=lambda path, data, request_id, link_id, remote_identity, requested_at: b"More text.\n", allow=RNS.Destination.ALLOW_ALL)
pages.register_request_handler("/file/notes.txt", response_generator=lambda path, data, request_id, link_id, remote_identity, requested_at: ["notes.txt", b"some notes"], allow=RNS.Destination.ALLOW_ALL)
print(RNS.hexrep(dest.hash, delimit=False), flush=True)
print(RNS.hexrep(pages.hash, delimit=False), flush=True)
while True:
    router.announce(dest.hash)
    pages.announce(app_data=b"Test pages")
    time.sleep(2)
