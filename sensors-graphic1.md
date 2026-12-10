# FTMS56 athlete and coach data flow

```mermaid
flowchart TD
    subgraph Physical Sensors
        H[Polar H10]
        P[Power2Max]
        M[Moxy]
        S[Sterzo]
        Z[Zwift Plays]
        K[KICKR v5]
    end

    H & P & M & S & Z & K --> F[ftms56 Sensor Hub]
    
    subgraph DIRCON
        F --> VH[vPolarH10]
        F --> VP[vPower2Max]
        F --> VM[vMoxy]
        F --> VS[vSterzo]
        F --> VK[Virtual KICKR BIKE PRO]
    end

    VH & VP & VM --> D[Trainer Dashboard]
    VK & VS --> W[Zwift]

```
