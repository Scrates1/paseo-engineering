--------------------------- MODULE Watch ---------------------------
EXTENDS Naturals
CONSTANT Fault
VARIABLES owners, gem, registered, delivery, claims, receipts, ack, late, obsolete, frozen
vars == <<owners, gem, registered, delivery, claims, receipts, ack, late, obsolete, frozen>>
Projects == {1, 2}

\* One serial 3p round, one independent Gemini slot, one terminal event.
Empty == /\ registered = FALSE /\ delivery = "none" /\ claims = 0
         /\ receipts = 0 /\ ack = FALSE /\ late = FALSE
         /\ obsolete = FALSE /\ frozen = 0
Init == /\ owners = {} /\ gem = FALSE /\ Empty

Reserve == /\ owners = {} \/ Fault = "Race"
           /\ \E p \in Projects \ owners : owners' = owners \cup {p}
           /\ UNCHANGED <<gem, registered, delivery, claims, receipts, ack, late, obsolete, frozen>>
Gemini == /\ gem' = ~gem
          /\ UNCHANGED <<owners, registered, delivery, claims, receipts, ack, late, obsolete, frozen>>
Register == /\ owners # {} /\ ~registered /\ registered' = TRUE
            /\ UNCHANGED <<owners, gem, delivery, claims, receipts, ack, late, obsolete, frozen>>
Ready == /\ ~obsolete /\ registered /\ ~ack /\ delivery = "none"
         /\ delivery' = "local"
         /\ UNCHANGED <<owners, gem, registered, claims, receipts, ack, late, obsolete, frozen>>
Ack == /\ ~obsolete /\ registered /\ ~ack /\ ack' = TRUE
       /\ UNCHANGED <<owners, gem, registered, delivery, claims, receipts, late, obsolete, frozen>>
Claim == /\ Fault # "Stall"
         /\ ~obsolete \/ Fault = "StaleClaim"
         /\ ~ack \/ Fault = "Late"
         /\ delivery = "local" \/ (Fault = "Retry" /\ delivery = "unknown")
         /\ delivery' = "unknown" /\ claims' = claims + 1 /\ late' = ack
         /\ UNCHANGED <<owners, gem, registered, receipts, ack, obsolete, frozen>>
Queued == /\ ~obsolete /\ delivery = "unknown" /\ ~ack /\ delivery' = "queued"
          /\ UNCHANGED <<owners, gem, registered, claims, receipts, ack, late, obsolete, frozen>>
Consume == /\ delivery \in {"unknown", "queued"}
           /\ ~obsolete \/ Fault = "StaleConsume"
           /\ ~ack \/ Fault = "Replay"
           /\ receipts' = receipts + 1 /\ ack' = TRUE
           /\ UNCHANGED <<owners, gem, registered, delivery, claims, late, obsolete, frozen>>
\* A confirmed replacement freezes the original claim count, even on a refused receipt.
Supersede == /\ registered /\ ~ack /\ ~obsolete
             /\ obsolete' = TRUE /\ frozen' = claims
             /\ UNCHANGED <<owners, gem, registered, delivery, claims, receipts, ack, late>>
\* Caller has confirmed stop. Old ticket no longer addresses any event.
Release == /\ owners # {} /\ owners' = {} /\ registered' = FALSE /\ delivery' = "none" /\ claims' = 0
           /\ receipts' = 0 /\ ack' = FALSE /\ late' = FALSE
           /\ obsolete' = FALSE /\ frozen' = 0 /\ UNCHANGED gem
Next == Reserve \/ Gemini \/ Register \/ Ready \/ Ack \/ Claim \/ Queued \/ Consume \/ Supersede \/ Release

TypeOK == /\ owners \subseteq Projects /\ gem \in BOOLEAN /\ registered \in BOOLEAN
          /\ delivery \in {"none", "local", "unknown", "queued"}
          /\ claims \in 0..1 /\ receipts \in 0..1 /\ ack \in BOOLEAN /\ late \in BOOLEAN
          /\ obsolete \in BOOLEAN /\ frozen \in 0..1
          /\ owners = {} => Empty
Exclusive == owners # Projects
Once == claims <= 1
UniqueReceipt == receipts <= claims
NoLateClaim == ~late
NoStaleClaim == obsolete => claims = frozen
NoStaleReceipt == obsolete => ~ack /\ receipts = 0
\* Eligible path only: notify enabled, stable identity and idle parent, fair ticks.
LiveSpec == Init /\ [][Next]_vars /\ WF_vars(Claim)
Handled == (delivery = "local" /\ ~ack) ~> (delivery # "local" \/ ack \/ obsolete)
====================================================================
