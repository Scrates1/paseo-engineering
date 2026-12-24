---- MODULE Balance ----
\* One lock holder. Rotation can interleave between its request and commit.
CONSTANTS BrokenWrite, BrokenCooldown, BrokenExpiry, BrokenFailure
VARIABLES pending, rotated, stale, visible, held, due, expired, backoff
vars == <<pending, rotated, stale, visible, held, due, expired, backoff>>
Init == /\ pending = FALSE /\ rotated = FALSE /\ stale = FALSE /\ visible = "unknown"
        /\ held = FALSE /\ due = TRUE /\ expired = FALSE /\ backoff = FALSE
TypeOK == /\ pending \in BOOLEAN /\ rotated \in BOOLEAN /\ stale \in BOOLEAN
          /\ visible \in {"unknown","available","exhausted"} /\ held \in BOOLEAN
          /\ due \in BOOLEAN /\ expired \in BOOLEAN /\ backoff \in BOOLEAN
NoOldWrite == ~stale
PersistentCooldown == held => ~due
ExpiredHidden == expired => visible = "unknown"
FailClosed == backoff => (visible = "unknown" /\ ~due)
Begin == /\ ~pending /\ ~backoff /\ pending' = TRUE /\ visible' = "unknown"
         /\ due' = FALSE /\ expired' = FALSE /\ backoff' = TRUE
         /\ UNCHANGED <<held, rotated, stale>>
Rotate == /\ pending /\ ~rotated /\ rotated' = TRUE /\ held' = FALSE
          /\ due' = TRUE /\ backoff' = FALSE /\ UNCHANGED <<pending, stale, visible, expired>>
Discard == /\ pending /\ rotated /\ pending' = FALSE /\ rotated' = FALSE
           /\ stale' = BrokenWrite /\ UNCHANGED <<visible, held, due, expired, backoff>>
Success == /\ pending /\ ~rotated /\ pending' = FALSE /\ backoff' = FALSE
           /\ visible' \in {"available","exhausted"} /\ held' = (visible' = "exhausted")
           /\ UNCHANGED <<rotated, stale, due, expired>>
Failure == /\ pending /\ ~rotated /\ pending' = FALSE
           /\ visible' = IF BrokenFailure THEN "available" ELSE "unknown"
           /\ UNCHANGED <<rotated, stale, held, due, expired, backoff>>
RetryBlocked == /\ ~pending /\ backoff /\ UNCHANGED vars
RetryReady == /\ ~pending /\ backoff /\ backoff' = FALSE /\ due' = ~held
              /\ UNCHANGED <<pending, rotated, stale, visible, held, expired>>
Expire == /\ ~pending /\ ~expired /\ visible /= "unknown" /\ expired' = TRUE
          /\ visible' = IF BrokenExpiry THEN visible ELSE "unknown"
          /\ due' = (~held \/ BrokenCooldown)
          /\ UNCHANGED <<pending, rotated, stale, held, backoff>>
Finish == Success \/ Failure \/ Discard
Next == Begin \/ Rotate \/ Finish \/ RetryBlocked \/ RetryReady \/ Expire
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Finish) /\ WF_vars(RetryReady)
Release == pending ~> ~pending
RetryProgress == (~pending /\ backoff) ~> ~backoff
====
