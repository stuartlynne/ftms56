# ftms56 — your training sensor hub

**Connect your equipment once. Use it with your training apps. Share the session with your coach.**

![Training equipment connects to an FTMS56 hub, which shares data with local apps and an optional remote coach.](docs/images/ftms56-sensor-hub.svg)

A trainer, a power meter, a heart-rate strap, a pair of controllers. Individually,
they work well. Getting them to work together across several applications can
mean repeated pairing, competing Bluetooth connections and missing data just
when you want to ride.

The **ftms56 family** puts a dedicated sensor hub between your equipment and the
applications that use it. The hub handles device connections, recovery and
sharing. Your training app concentrates on the ride; your dashboard gets the
measurements it needs; your coach can follow supported data remotely.

It began by adding virtual shifting to a Wahoo KICKR5. It is growing into a
practical way to make the whole training setup easier to live with.

## One setup, several uses

- **Ride and analyse at the same time.** Share sensor measurements with Zwift and
  a compatible dashboard without making each application compete for its own
  connection to every physical device.
- **Choose what your apps see.** Present a combined virtual trainer for simple
  pairing, or separate power, heart-rate and muscle-oxygen devices for richer
  analysis.
- **Keep useful equipment in service.** Add virtual shifting to a supported
  KICKR5 and use your preferred external power meter as the power source.
- **Make the controls suit you.** Swap the Zwift Play steering and shifting
  buttons, adjust repeat behaviour and tune shift feedback.
- **Bring your coach into the session.** Send supported live readings over an
  encrypted connection, with recordings retained at the coach end.

> **Latest ride check — 10 December 2026:** a successful 45-minute workout with
> DIRCON feeding both Zwift and Trainer Dashboard. This is a real-use result for
> the tested setup; wider device and application testing is ongoing.

## Virtual devices that fit the application

A virtual device lets the hub present your equipment in a form an application
already understands. **DIRCON**, also called Direct Connect, carries those
connections over your local network.

For Zwift, the hub can present a single **KICKR BIKE PRO composed device**. It
brings together the selected power source, trainer cadence and resistance,
heart rate, Play controls and virtual shifting. That makes the pairing screen
much simpler.

For a dashboard, the same hub can offer individual devices alongside it:

| Virtual device | What it makes available |
| --- | --- |
| **vPower2Max** | Independent power-meter measurements |
| **vPolarH10** | Heart rate and the original beat-to-beat RR intervals |
| **vMoxy** | Muscle oxygen and total haemoglobin measurements |
| **vSterzo** | Steering input for compatible applications |

Separate sensor feeds preserve information that a combined trainer feed may
not carry—particularly the RR intervals used in heart-rate variability analysis.
The physical sensors stay connected to the hub even when you hide their separate
virtual advertisements.

Choose one advertised trainer at a time, then enable the other virtual devices
you need. Support depends on the application: Zwift and the project's Trainer
Dashboard have been tested; other applications need their own compatibility checks.

## A small, dedicated part of the training setup

The hub can run on a separate Linux computer near the bike. It has no game to
render and no analysis window to keep open. Its job is to maintain device
connections and deliver the data.

The design includes automatic reconnection and, for supported trainers, a
primary and standby connection over DIRCON and Bluetooth LE. An external power
meter can be the preferred source with trainer power as a fallback. Connection
status and sample freshness are visible, so a connected application and a
working sensor are not mistaken for the same thing.

A browser-based interface keeps everyday management together:

**Overview · Devices · Shifting · Coaching · Diagnostics**

Set it up once, then return when you want to change a device, adjust your
controls or check a connection. The aim is fewer interruptions and less pairing
work before each ride.

## Your coach can be there, wherever you train

Imagine a video call during a coached session. Your coach can watch your posture
and breathing while seeing the numbers from your training setup update alongside
the conversation. Afterwards, the supported session data is already on the
coach's computer.

The remote link uses **Cloudflare WebSockets** to connect the athlete and coach
applications. Measurements are encrypted between those applications; Cloudflare
relays them without storing a workout archive.

```mermaid
flowchart LR
    A["Athlete's hub"] <-->|"Encrypted data"| C["Cloudflare relay"]
    C <-->|"Encrypted data"| B["Coach's app"]
    style A fill:#fffef9,stroke:#126c58,color:#193739
    style C fill:#e5eee1,stroke:#126c58,color:#193739
    style B fill:#fffef9,stroke:#126c58,color:#193739
```

The athlete pastes a coach/client code into the hub and chooses which saved
coaches receive data. One athlete can share with more than one coach. Each
coach's app keeps clients and recordings separate.

If the coach is offline, a bounded local queue retains supported samples for
later delivery. Reconnection catches up the recording while keeping delayed
history separate from the live display. Local riding does not depend on the
coach being online.

**Low running cost is a design goal.** The relay handles small measurement
messages while the coach's computer stores the recordings. Cloudflare offers
free-tier Workers and SQLite-backed Durable Objects, making small deployments
possible within its allowances. Actual cost depends on usage and current limits;
this is not a promise of unlimited free service.
[Cloudflare pricing](https://developers.cloudflare.com/durable-objects/platform/pricing/).

## From live numbers to the coach's own software

The coach application already provides a web interface, live trainer and virtual
gear readings, saved capture sessions and CSV downloads. Local MCP interfaces
also make supported data available to scripts and AI tools.

The next step is to carry independent sensor streams and **re-create virtual
devices at the coach end**. Coaching software could then connect to an athlete's
remote power meter, HRM or Moxy much as it would connect to nearby equipment.

```mermaid
flowchart TD
    R["Coach receives an athlete's data"] --> L["Live readings + saved CSV sessions"]
    R -.-> F["FIT workout files"]
    R -.-> V["Re-created virtual sensors"]
    V -.-> D["DIRCON or BLE"]
    D -.-> S["Coach's preferred software"]
    R -.-> J["Direct live API integration"]
    J -.-> S
    style R fill:#193739,stroke:#193739,color:#fffef9
    style L fill:#e5eee1,stroke:#126c58,color:#193739
```

*Solid lines show current functionality; dashed lines show planned extensions.*

Today, the remote measurement stream carries **trainer power, cadence, speed and
virtual gearing**. Independent power-meter, HR/RR and Moxy streams are available
locally; sending them to coaches is planned. FIT export, automatic workout
boundaries, and coach-side DIRCON/BLE reconstruction are also planned. Initial
reconstructed-device use will focus on one selected athlete at a time, with
compatibility checked against the coach's software.

## Try it, help shape it

ftms56 is an actively developed project with working hardware integrations and
real ride testing. Linux is the current supported hub platform. The first
installation still needs some technical setup; the browser interface handles
routine use afterwards.

Start with the equipment you have and the part that would help most: virtual
shifting, shared sensor access, a dashboard alongside Zwift, or an initial
remote coaching session.

- [Installation and configuration](README-Details.md#install)
- [Coach application setup](docs/coach-app.md)
- [Current remote data support](docs/remote-trainer-data.md)
- [Detailed athlete and coach diagrams](ftms-graphic1.md)
- [Moxy and Polar dashboard integration](docs/moxy.md)

Device reports, application compatibility results and feedback from actual
workouts will help turn a useful personal setup into something more riders and
coaches can rely on.
