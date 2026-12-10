# FTMS56 athlete and coach data flow

Solid lines show current paths; dashed lines show planned extensions. The coach
link currently carries trainer telemetry and virtual gearing—independent sensor
streams and coach-side device reconstruction are next steps.

## Athlete

```mermaid
flowchart TD
    subgraph Athlete["Athlete — physical devices and local applications"]
        K["KICKR trainer"] <-->|"DIRCON / BLE"| F["ftms56 Sensor Hub"]
        P["Power2Max"] -->|"BLE"| F
        H["Polar H10 — HR + RR"] -->|"BLE"| F
        M["Moxy — SmO₂ + tHb"] -->|"BLE"| F
        PLAY["Zwift Play controllers"] <-->|"BLE"| F
        ST["Sterzo"] <-->|"BLE"| F

        subgraph LocalDevices["Virtual devices — separate DIRCON advertisements"]
            B["KICKR BIKE PRO — composed device<br/>Selected power + trainer cadence<br/>Heart rate + resistance control<br/>Play buttons + virtual shifting"]
            VP["vPower2Max<br/>Independent meter measurements"]
            VH["vPolarH10<br/>Heart rate + original RR intervals"]
            VM["vMoxy<br/>Original SmO₂ / tHb measurements"]
            VS["vSterzo<br/>Steering"]
        end

        F <--> B
        F --> VP
        F --> VH
        F --> VM
        F <--> VS

        B <-->|"DIRCON"| Z["Zwift"]
        VS <-->|"DIRCON"| Z
        VP -->|"DIRCON"| D["Trainer Dashboard"]
        VH -->|"DIRCON"| D
        VM -->|"DIRCON"| D

        F --> LM["Local MCP<br/>Readings + sensor events"]
        LM --> LA["Dashboard / scripts / AI"]

        F -->|"Trainer telemetry + virtual gearing"| C["ftms_client exporter<br/>Selected coach destinations<br/>Durable queue + sequence numbers"]
        F -.->|"Extend with independent sensor streams<br/>Identity + timestamps + raw measurements"| C
    end
```

## Cloudflare relay

```mermaid
flowchart LR
    C["ftms_client"] <-->|"WSS"| CF["Cloudflare<br/>Worker + Durable Objects"]
    CF <-->|"WSS"| R["ftms56-coach"]
```

Measurements and acknowledgements are encrypted end to end. Cloudflare provides
authenticated routing, with no measurement archive.

## Coach

```mermaid
flowchart TD
    subgraph Coach["Coach — ftms56-coach"]
        R["Coach receiver<br/>Authenticate + decrypt<br/>Separate athletes and streams"]
        R --> J["Durable receive journal<br/>Deduplicate + acknowledge"]
        J --> CSV["CSV archives<br/>Per athlete / capture session"]
        J -.-> FIT["FIT activities<br/>Per athlete / workout"]

        R --> GUI["Coach Web GUI<br/>Live readings + management"]
        R --> MCP["Coach MCP"]
        MCP --> A["Dashboard / scripts / AI"]

        R -.->|"Fresh samples only"| V["Reconstruct selected athlete's devices<br/>Composed trainer + separate sensors<br/>vPowerMeter / vHRM with RR / vMoxy"]

        V -.-> DC["DIRCON endpoints<br/>Separate mDNS advertisements"]
        V -.-> BLE["BLE peripheral emulation<br/>Matching GATT profiles"]
        DC -.-> T["Coaching software"]
        BLE -.-> T
        R -.->|"Direct JSON/API integration"| T
    end
```

The composed BIKE PRO simplifies Zwift pairing. The separate sensor endpoints
preserve details such as Polar RR intervals that the combined trainer profile
cannot carry. At the coach end, those same profiles can be reconstructed from
the independent streams; archive catch-up stays separate from live device output.
