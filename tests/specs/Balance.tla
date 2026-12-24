---- MODULE Balance ----
\* One lock holder and a waiter for the new binding during the final rename.
CONSTANTS BrokenWrite, BrokenCooldown, BrokenExpiry, BrokenFailure, BrokenMerge
VARIABLES pending, rotated, stale, visible, held, due, expired, backoff, waiter
vars == <<pending, rotated, stale, visible, held, due, expired, backoff, waiter>>
Init == /\ pending = FALSE /\ rotated = FALSE /\ stale = FALSE /\ visible = "unknown"
        /\ waiter = "none"
        /\ held = FALSE /\ due = TRUE /\ expired = FALSE /\ backoff = FALSE
TypeOK == /\ pending \in BOOLEAN /\ rotated \in BOOLEAN /\ stale \in BOOLEAN
          /\ waiter \in {"none","queued","admitted"}
          /\ visible \in {"unknown","available","exhausted"} /\ held \in BOOLEAN
          /\ due \in BOOLEAN /\ expired \in BOOLEAN /\ backoff \in BOOLEAN
NoOldWrite == ~stale
PersistentCooldown == held => ~due
ExpiredHidden == expired => visible = "unknown"
FailClosed == backoff => (visible = "unknown" /\ ~due)
OwnRequest == waiter = "admitted" => pending
Start == /\ ~pending /\ ~backoff /\ visible' = "unknown"
         /\ due' = FALSE /\ expired' = FALSE /\ backoff' = TRUE
         /\ UNCHANGED <<held, rotated, stale>>
Begin == /\ Start /\ waiter = "none" /\ UNCHANGED waiter /\ pending' = TRUE
Rotate == /\ pending /\ ~rotated /\ rotated' = TRUE /\ held' = FALSE
          /\ waiter' = "none"
          /\ due' = TRUE /\ backoff' = FALSE /\ UNCHANGED <<pending, stale, visible, expired>>
Queue == /\ pending /\ rotated /\ waiter = "none" /\ waiter' = "queued"
         /\ UNCHANGED <<pending, rotated, stale, visible, held, due, expired, backoff>>
Discard == /\ pending /\ rotated /\ pending' = FALSE /\ rotated' = FALSE
           /\ stale' = BrokenWrite /\ UNCHANGED <<visible, held, due, expired, backoff, waiter>>
TakeOver == /\ Start /\ waiter = "queued" /\ waiter' = "admitted" /\ pending' = ~BrokenMerge
Success == /\ pending /\ ~rotated /\ pending' = FALSE /\ backoff' = FALSE
           /\ waiter' = "none"
           /\ visible' \in {"available","exhausted"} /\ held' = (visible' = "exhausted")
           /\ UNCHANGED <<rotated, stale, due, expired>>
Failure == /\ pending /\ ~rotated /\ pending' = FALSE
           /\ waiter' = "none"
           /\ visible' = IF BrokenFailure THEN "available" ELSE "unknown"
           /\ UNCHANGED <<rotated, stale, held, due, expired, backoff>>
RetryBlocked == /\ ~pending /\ backoff /\ UNCHANGED vars
RetryReady == /\ ~pending /\ backoff /\ backoff' = FALSE /\ due' = ~held
              /\ UNCHANGED <<pending, rotated, stale, visible, held, expired, waiter>>
Expire == /\ ~pending /\ ~expired /\ visible /= "unknown" /\ expired' = TRUE
          /\ visible' = IF BrokenExpiry THEN visible ELSE "unknown"
          /\ due' = (~held \/ BrokenCooldown)
          /\ UNCHANGED <<pending, rotated, stale, held, backoff, waiter>>
Finish == Success \/ Failure \/ Discard
Next == Begin \/ Rotate \/ Queue \/ TakeOver \/ Finish \/ RetryBlocked \/ RetryReady \/ Expire
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Finish) /\ WF_vars(RetryReady) /\ WF_vars(TakeOver)
WaiterProgress == (waiter = "queued") ~> (waiter = "admitted")
Release == pending ~> ~pending
RetryProgress == (~pending /\ backoff) ~> ~backoff
====
