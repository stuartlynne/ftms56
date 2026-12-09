"""Coach control connection and authenticated peer heartbeat state."""
import json
import secrets
import threading
import time

from .. import remote_protocol as protocol
from ..remote_data import DATA_PROTOCOL, DataSession, validate_snapshot


class CoachLink(threading.Thread):
    def __init__(self, store, directory):
        super().__init__(daemon=True, name="ftms56-coach-relay")
        self.store, self.directory = store, directory
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.pending = {}
        self.peers = {}
        self.status = "Register a coach code first"
        self.last_relay = None

    def snapshot(self):
        now = time.monotonic()
        with self.lock:
            return {"status": self.status, "ok": self.last_relay is not None and now-self.last_relay < protocol.STALE,
                    "pending": [dict(connection_id=k, client_code=v["client_code"], public_key=v["public_key"])
                                for k,v in self.pending.items()],
                    "clients": [{"client_code":p["client_code"], "ok":p["last_pong"] is not None and now-p["last_pong"]<protocol.STALE,
                                 "heartbeat_age_s":None if p["last_pong"] is None else round(now-p["last_pong"],1),
                                 "data_encrypted":p["data"].box is not None,
                                 "sample_age_s":None if p.get("live_at") is None else round(now-p["live_at"],1),
                                 "live":p.get("live") if p.get("live_at") is not None and now-p["live_at"]<5 else None}
                                for p in self.peers.values()]}

    def approve(self, connection_id):
        with self.lock:
            pending = self.pending.get(connection_id)
            if not pending:
                raise ValueError("Connection is no longer pending")
            self.store.approve_key(pending["client_code"], pending["public_key"])

    def receive_data(self, peer, payload, now):
        if payload.get("type") != "sync":
            raise ValueError("Unsupported data message")
        live = payload.get("live")
        if live is not None:
            validate_snapshot(live)
        archive = payload.get("archive")
        reply = {"type":"ack"}
        if archive is not None:
            stream = archive["stream"]
            if archive["type"] == "open":
                ack = self.store.begin_stream(peer["client_code"], stream, stream, archive["first_seq"])
            elif archive["type"] == "batch":
                events = archive["events"]
                if not isinstance(events,list) or not 1<=len(events)<=4:
                    raise ValueError("Invalid recording batch")
                for event in events:
                    validate_snapshot(event["payload"])
                ack = self.store.receive(peer["client_code"], stream, events)
            else:
                raise ValueError("Unsupported archive operation")
            reply.update(stream=stream, ack=ack)
        peer["live"] = live
        peer["live_at"] = now if live is not None else None
        return reply

    def run(self):
        delay = 1
        while not self.stop.is_set():
            try:
                snapshot = self.store.snapshot()
                if not snapshot["coach"] or not snapshot["coach"]["registered"]:
                    self.stop.wait(1)
                    continue
                identity = self.store.identity(self.directory)
                code = identity["code"]
                route = protocol.resolve(self.directory, code)
                if route["coach_public_key"] != identity["public_key"]:
                    raise ValueError("Directory coach identity mismatch")
                self.status = "Connecting to relay"
                with protocol.connect(route["relay"]+"/v1/coach/"+code) as ws:
                    protocol.authenticate(ws, "coach", code, identity)
                    started = time.monotonic()
                    last_send = 0
                    root_pending = {}
                    delay = 1
                    def peer_send(connection_id, body):
                        protocol.send(ws,{"type":"peer","connection_id":connection_id,
                            "message":protocol.signed(identity["private_key"],dict(body,session=connection_id))})
                    while not self.stop.is_set():
                        now=time.monotonic()
                        if now-(self.last_relay or started)>protocol.STALE:
                            raise TimeoutError("Relay heartbeat timed out")
                        if now-last_send>=protocol.INTERVAL:
                            nonce=secrets.token_hex(16);root_pending[nonce]=now
                            protocol.send(ws,{"type":"ping","nonce":nonce});last_send=now
                        roster={c["code"]:c for c in self.store.snapshot()["clients"]}
                        with self.lock:
                            for conn,pending in list(self.pending.items()):
                                client=roster.get(pending["client_code"])
                                if not client or not client["active"] or (client["public_key"] and client["public_key"] != pending["public_key"]):
                                    protocol.send(ws,{"type":"reject","connection_id":conn,"error":"Client disabled or device identity not approved"})
                                    self.pending.pop(conn,None)
                                elif client["public_key"]:
                                    if any(p["client_code"]==client["code"] for p in self.peers.values()):
                                        protocol.send(ws,{"type":"reject","connection_id":conn,"error":"Client already connected"})
                                        self.pending.pop(conn,None);continue
                                    protocol.send(ws,{"type":"admit","connection_id":conn})
                                    self.peers[conn]=dict(pending,last_pong=None,last_ping=0,pings={},joined=now,data=DataSession(conn,"coach"))
                                    self.pending.pop(conn,None)
                                    peer_send(conn,{"type":"welcome","coach_code":code,"client_code":client["code"],
                                        "data_protocol":DATA_PROTOCOL,"data_key":self.peers[conn]["data"].public})
                            for conn,peer in list(self.peers.items()):
                                client=roster.get(peer["client_code"])
                                if not client or not client["active"] or client["public_key"]!=peer["public_key"] or now-(peer["last_pong"] or peer["joined"])>protocol.STALE:
                                    protocol.send(ws,{"type":"reject","connection_id":conn,"error":"Connection disabled or heartbeat timed out"})
                                    self.peers.pop(conn,None);continue
                                if now-peer["last_ping"]>=protocol.INTERVAL:
                                    nonce=secrets.token_hex(16);peer["pings"][nonce]=now;peer["last_ping"]=now
                                    peer_send(conn,{"type":"ping","nonce":nonce})
                                peer["pings"]={n:t for n,t in peer["pings"].items() if now-t<=protocol.STALE}
                        try:message=json.loads(ws.recv(timeout=.5))
                        except TimeoutError:continue
                        kind=message.get("type")
                        if kind=="error":raise ValueError(message.get("error","Relay rejected connection"))
                        if kind=="pong" and message.get("nonce") in root_pending:
                            sent=root_pending.pop(message["nonce"])
                            if now-sent<=protocol.STALE:self.last_relay=now;self.status="Relay connected"
                        elif kind=="pending":
                            with self.lock:self.pending[message["connection_id"]]=message
                        elif kind=="client_closed":
                            with self.lock:
                                self.pending.pop(message["connection_id"],None);self.peers.pop(message["connection_id"],None)
                        elif kind=="peer":
                            conn=message["connection_id"]
                            with self.lock:
                                peer=self.peers.get(conn)
                                if not peer:continue
                                try:body=protocol.verified(peer["public_key"],message["message"],conn)
                                except ValueError:
                                    protocol.send(ws,{"type":"reject","connection_id":conn,"error":"Invalid peer signature"})
                                    self.peers.pop(conn,None);continue
                                if body["type"] in ("data-key", "encrypted"):
                                    try:
                                        if body["type"] == "data-key":
                                            if body.get("protocol") != DATA_PROTOCOL:
                                                raise ValueError("Unsupported data protocol")
                                            peer["data"].establish(body["public_key"])
                                        else:
                                            payload = peer["data"].decrypt(body)
                                            reply = self.receive_data(peer, payload, now)
                                            peer_send(conn, peer["data"].encrypt(reply))
                                    except Exception:
                                        # Isolate bad payloads/storage errors to this peer. Never ACK a failed commit.
                                        protocol.send(ws,{"type":"reject","connection_id":conn,"error":"Recording rejected or storage unavailable"})
                                        self.peers.pop(conn,None)
                                    continue
                                if body["type"]=="ping":peer_send(conn,{"type":"pong","nonce":body["nonce"]})
                                elif body["type"]=="pong" and body.get("nonce") in peer["pings"]:
                                    sent=peer["pings"].pop(body["nonce"])
                                    if now-sent<=protocol.STALE:peer["last_pong"]=now
                        root_pending={n:t for n,t in root_pending.items() if now-t<=protocol.STALE}
            except Exception as exc:
                self.status=str(exc) if isinstance(exc,(ValueError,TimeoutError)) else "Relay unavailable; retrying"
            finally:
                with self.lock:self.last_relay=None;self.pending.clear();self.peers.clear()
            if self.stop.wait(delay):break
            delay=min(15,delay*2)
