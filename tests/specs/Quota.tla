---- MODULE Quota ----
EXTENDS Naturals
\* Two ordinary clients contend for the device lock. Transitions linearize
\* after the in-lock recheck. A live response can prove only its own call.
CONSTANTS BrokenHit, BrokenProof, BrokenZero, BrokenLogin, BrokenReplay, BrokenElapsed
VARIABLES waiting, status, bound, reads, proof, fresh, invalid
vars == <<waiting, status, bound, reads, proof, fresh, invalid>>
Init == /\ waiting = 0 /\ status = "unknown" /\ bound = FALSE /\ reads = 0
        /\ proof = FALSE /\ fresh = FALSE /\ invalid = FALSE
TypeOK == /\ waiting \in 0..2 /\ status \in {"unknown", "available", "exhausted"}
          /\ reads \in 0..2 /\ bound \in BOOLEAN /\ proof \in BOOLEAN
          /\ fresh \in BOOLEAN /\ invalid \in BOOLEAN
SingleRead == reads <= 1 \/ (invalid /\ reads = 2)
ForcedOnly == proof => fresh
KeepZero == bound => status = "exhausted"
LoginScoped == invalid => status = "unknown"
Queue == /\ waiting < 2 /\ waiting' = waiting + 1
         /\ UNCHANGED <<status, bound, reads, proof, fresh, invalid>>
Load == /\ waiting > 0 /\ status = "unknown" /\ waiting' = waiting - 1
        /\ status' \in {"available", "exhausted"} /\ bound' = (status' = "exhausted")
        /\ reads' = 1 /\ proof' = FALSE /\ fresh' = FALSE /\ invalid' = FALSE
Hit == /\ waiting > 0 /\ status /= "unknown" /\ waiting' = waiting - 1
       /\ reads' = (IF BrokenHit THEN 2 ELSE 0) /\ proof' = BrokenProof /\ fresh' = FALSE
       /\ UNCHANGED <<status, bound, invalid>>
Reject == /\ bound /\ status' = (IF BrokenZero THEN "available" ELSE status)
          /\ reads' = 1 /\ proof' = FALSE /\ fresh' = TRUE /\ UNCHANGED <<waiting, bound, invalid>>
Confirm == /\ status' \in {"available", "exhausted"} /\ bound' = (status' = "exhausted")
           /\ reads' = 1 /\ proof' = TRUE /\ fresh' = TRUE /\ invalid' = FALSE /\ UNCHANGED waiting
Invalidate == /\ invalid = FALSE /\ status' = (IF BrokenLogin THEN status ELSE "unknown")
              /\ bound' = FALSE /\ reads' = 0 /\ proof' = FALSE /\ fresh' = FALSE /\ invalid' = TRUE /\ UNCHANGED waiting
Replay == /\ invalid /\ status' = (IF BrokenReplay THEN "available" ELSE "unknown")
          /\ reads' = 2 /\ UNCHANGED <<waiting, bound, proof, fresh, invalid>>
ElapsedSibling == /\ invalid /\ status' = (IF BrokenElapsed THEN "unknown" ELSE "exhausted")
                  /\ reads' = 1 /\ proof' = FALSE /\ fresh' = TRUE /\ invalid' = FALSE
                  /\ bound' = TRUE /\ UNCHANGED waiting
Serve == Load \/ Hit
Next == Queue \/ Serve \/ Reject \/ Confirm \/ Invalidate \/ Replay \/ ElapsedSibling
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Serve)
ServiceProgress == (waiting = 2) ~> (waiting < 2)
====
