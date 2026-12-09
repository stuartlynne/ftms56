import { DurableObject } from "cloudflare:workers";

interface Env { DIRECTORY: DurableObjectNamespace; }
interface State {
  purpose?: string; messages?: number;
  role: "coach" | "client"; code: string; id: string; nonce: string;
  authenticated: boolean; authenticating?: boolean; approved: boolean;
  coach_key: string; public_key?: string; client_code?: string;
  opened: number; seen: number; rate_at: number; rate_count: number;
}
const json = (body: unknown, status=200) => Response.json(body, {status,headers:{"Cache-Control":"no-store"}});
const send = (ws: WebSocket, body: unknown) => ws.send(JSON.stringify(body));

export class CoachRoom extends DurableObject<Env> {
  state(ws: WebSocket): State { return ws.deserializeAttachment() as State; }
  coach(): WebSocket | undefined {
    return this.ctx.getWebSockets().find(w => {const s=this.state(w);return s.role==="coach"&&s.authenticated;});
  }
  client(id: string): WebSocket | undefined {
    return this.ctx.getWebSockets().find(w => {const s=this.state(w);return s.role==="client"&&s.id===id;});
  }
  reject(ws: WebSocket, error: string): void {
    try {send(ws,{type:"error",error});} catch {}
    this.detach(ws);
    ws.close(1008,"Connection rejected");
  }
  detach(ws: WebSocket): void {
    const s=this.state(ws);
    if(!s || s.purpose) return;
    ws.serializeAttachment({...s,authenticated:false,approved:false});
    if(s.role==="coach"&&s.authenticated){
      for(const other of this.ctx.getWebSockets()){
        if(this.state(other).role==="client"){
          other.serializeAttachment({...this.state(other),authenticated:false,approved:false});
          try{send(other,{type:"error",error:"Coach offline"});other.close(1012,"Coach offline");}catch{}
        }
      }
    }else if(s.role==="client"){
      const coach=this.coach();if(coach)try{send(coach,{type:"client_closed",connection_id:s.id});}catch{}
    }
  }
  async fetch(request: Request): Promise<Response> {
    if(request.method!=="GET")return json({error:"method_not_allowed"},405);
    if(request.headers.get("Upgrade")?.toLowerCase()!=="websocket")return json({error:"websocket_required"},426);
    const path=new URL(request.url).pathname;
    if(path==="/_infra/coaches/ws"){
      if(this.ctx.getWebSockets().length>=4)return json({error:"busy"},429);
      const pair=new WebSocketPair();pair[1].serializeAttachment({purpose:"infrastructure-probe",messages:0});
      this.ctx.acceptWebSocket(pair[1]);return new Response(null,{status:101,webSocket:pair[0]});
    }
    const match=path.match(/^\/v1\/(coach|client)\/([0-9]{8})$/);
    if(!match)return json({error:"not_found"},404);
    const role=match[1] as "coach"|"client",code=match[2];
    const response=await this.env.DIRECTORY.getByName("registry").fetch(new Request("https://directory/v1/resolve/"+code));
    if(response.status!==200)return json({error:"unknown_coach"},404);
    const entry=await response.json<{coach_public_key:string}>();
    if(role==="client"&&!this.coach())return json({error:"coach_offline"},503);
    if(this.ctx.getWebSockets().length>=32)return json({error:"busy"},429);
    const pair=new WebSocketPair(),now=Date.now();
    const s:State={role,code,id:crypto.randomUUID(),nonce:crypto.randomUUID(),authenticated:false,approved:false,
      coach_key:entry.coach_public_key,opened:now,seen:now,rate_at:now,rate_count:0};
    pair[1].serializeAttachment(s);this.ctx.acceptWebSocket(pair[1]);
    send(pair[1],{type:"challenge",role,connection_id:s.id,nonce:s.nonce});
    await this.ctx.storage.setAlarm(Date.now()+15000);
    return new Response(null,{status:101,webSocket:pair[0]});
  }
  async webSocketMessage(ws: WebSocket, raw: string | ArrayBuffer): Promise<void> {
    const s=this.state(ws);
    if(s.purpose==="infrastructure-probe"){
      if(raw!=="probe"||(s.messages||0)>=4){ws.close(1008,"Unsupported probe message");return;}
      s.messages=(s.messages||0)+1;ws.serializeAttachment(s);send(ws,{component:"coach-room",websocket:true,messages:s.messages});return;
    }
    if(typeof raw!=="string"||raw.length>8192){this.reject(ws,"Message too large");return;}
    const now=Date.now();
    if(now-s.rate_at>1000){s.rate_at=now;s.rate_count=0;}
    if(++s.rate_count>(s.role==="coach"?240:30)){this.reject(ws,"Rate limit");return;}
    s.seen=now;ws.serializeAttachment(s);
    let msg:any;try{msg=JSON.parse(raw);}catch{this.reject(ws,"Invalid JSON");return;}
    if(!msg||typeof msg!=="object"){this.reject(ws,"Invalid message");return;}
    if(!s.authenticated){
      if(s.authenticating||msg.type!=="auth"||now-s.opened>15000){this.reject(ws,"Authentication required");return;}
      s.authenticating=true;ws.serializeAttachment(s);
      const client=s.role==="client"?msg.client_code:"";
      if((s.role==="client"&&(typeof client!=="string"||!/^\d{8}$/.test(client)))||
         typeof msg.public_key!=="string"||msg.public_key.length!==44||typeof msg.signature!=="string"||msg.signature.length!==88){this.reject(ws,"Invalid identity");return;}
      if(s.role==="coach"&&msg.public_key!==s.coach_key){this.reject(ws,"Wrong coach identity");return;}
      try{
        const key=await crypto.subtle.importKey("raw",Uint8Array.from(atob(msg.public_key),c=>c.charCodeAt(0)),"Ed25519",false,["verify"]);
        const text=`ftms56:socket:v1\n${s.role}\n${s.code}\n${s.id}\n${s.nonce}\n${client}\n${msg.public_key}`;
        if(!await crypto.subtle.verify("Ed25519",key,Uint8Array.from(atob(msg.signature),c=>c.charCodeAt(0)),new TextEncoder().encode(text))){this.reject(ws,"Invalid signature");return;}
      }catch{this.reject(ws,"Invalid identity");return;}
      if(s.role==="coach"&&this.coach()){this.reject(ws,"Coach already connected");return;}
      if(s.role==="client"&&!this.coach()){this.reject(ws,"Coach offline");return;}
      s.authenticated=true;s.public_key=msg.public_key;s.client_code=client;ws.serializeAttachment(s);
      if(s.role==="coach")send(ws,{type:"ready"});
      else{
        send(ws,{type:"waiting"});send(this.coach()!,{type:"pending",connection_id:s.id,client_code:client,public_key:s.public_key});
      }
      return;
    }
    if(msg.type==="ping"&&typeof msg.nonce==="string"&&msg.nonce.length<=64){send(ws,{type:"pong",nonce:msg.nonce});return;}
    if(s.role==="coach"&&(msg.type==="admit"||msg.type==="reject")){
      const client=this.client(msg.connection_id);if(!client)return;
      if(msg.type==="reject"){this.reject(client,"Coach declined or disabled connection");return;}
      const cs=this.state(client);if(!cs.authenticated){this.reject(ws,"Cannot admit unauthenticated client");return;}
      cs.approved=true;client.serializeAttachment(cs);return;
    }
    if(msg.type==="peer"){
      const body=msg.message?.body;
      // Only signed controls/key exchange and opaque encrypted payloads are forwarded.
      if(!body||!["welcome","ping","pong","data-key","encrypted"].includes(body.type)||typeof msg.message.signature!=="string"||msg.message.signature.length!==88){this.reject(ws,"Unsupported peer envelope");return;}
      if(s.role==="coach"){
        const client=this.client(msg.connection_id);if(!client)return;
        const cs=this.state(client);if(!cs.approved||body.session!==cs.id){this.reject(ws,"Invalid peer session");return;}
        send(client,{type:"peer",message:msg.message});
      }else{
        if(!s.approved||body.session!==s.id){this.reject(ws,"Coach approval required");return;}
        const coach=this.coach();if(!coach){this.reject(ws,"Coach offline");return;}
        send(coach,{type:"peer",connection_id:s.id,message:msg.message});
      }
      return;
    }
    this.reject(ws,"Unsupported message");
  }
  async alarm():Promise<void>{
    let live=false;
    for(const ws of this.ctx.getWebSockets()){
      const s=this.state(ws);if(s.purpose)continue;
      if((!s.authenticated&&Date.now()-s.opened>15000)||
         (s.role==="client"&&!s.approved&&Date.now()-s.opened>120000)||Date.now()-s.seen>30000){this.reject(ws,"Connection timed out");}
      else live=true;
    }
    if(live)await this.ctx.storage.setAlarm(Date.now()+15000);
  }
  webSocketClose(ws:WebSocket,code:number):void{this.detach(ws);ws.close(code===1000?1000:1001,"Connection closed");}
  webSocketError(ws:WebSocket):void{this.detach(ws);ws.close(1011,"Connection error");}
}
