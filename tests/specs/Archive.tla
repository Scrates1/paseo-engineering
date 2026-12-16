---- MODULE Archive ----
\* One registered scout and one protected worker plus a bystander and a descendant.
\* After the last interference, identity and quiescence stabilize. Sends and durable
\* observations are distinct so a crash between them can delay confirmation.
CONSTANTS BrokenEarly, BrokenGate, BrokenBinding, BrokenBusy, BrokenCascade, BrokenReadback, BrokenWorkspace
VARIABLES evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace
vars == <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>
Init == evidence = FALSE /\ earlySent = FALSE /\ earlyAck = FALSE /\ verified = FALSE /\ bound = FALSE /\ idle = FALSE /\ leaf = FALSE /\ vacant = FALSE /\ sent = FALSE /\ ack = FALSE /\ workspace = FALSE
TypeOK == evidence \in BOOLEAN
       /\ earlySent \in BOOLEAN
       /\ earlyAck \in BOOLEAN
       /\ verified \in BOOLEAN
       /\ bound \in BOOLEAN
       /\ idle \in BOOLEAN
       /\ leaf \in BOOLEAN
       /\ vacant \in BOOLEAN
       /\ sent \in BOOLEAN
       /\ ack \in BOOLEAN
       /\ workspace \in BOOLEAN
EvidenceFirst == earlySent => (evidence \/ verified)
FinalGate == sent => verified
SameDispatch == sent => bound
Quiescent == sent => idle
NoCascade == sent => leaf
Confirmed == (ack => sent) /\ (earlyAck => earlySent)
NoBypass == workspace => (vacant /\ ack /\ earlyAck)

Evidence ==
    /\ ~evidence
    /\ evidence' = TRUE
    /\ UNCHANGED <<earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

EarlyArchive ==
    /\ ~earlySent
    /\ evidence \/ verified \/ BrokenEarly
    /\ earlySent' = TRUE
    /\ UNCHANGED <<evidence, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

EarlyConfirm ==
    /\ ~earlyAck
    /\ earlySent
    /\ earlyAck' = TRUE
    /\ UNCHANGED <<evidence, earlySent, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

Accept ==
    /\ ~verified
    /\ verified' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, bound, idle, leaf, vacant, sent, ack, workspace>>

Match ==
    /\ ~bound
    /\ bound' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, idle, leaf, vacant, sent, ack, workspace>>

Drain ==
    /\ ~idle
    /\ idle' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, leaf, vacant, sent, ack, workspace>>

Detach ==
    /\ ~leaf
    /\ leaf' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, vacant, sent, ack, workspace>>

Leave ==
    /\ ~vacant
    /\ vacant' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, sent, ack, workspace>>

Archive ==
    /\ ~sent
    /\ (verified \/ BrokenGate) /\ (bound \/ BrokenBinding)
    /\ (idle \/ BrokenBusy) /\ (leaf \/ BrokenCascade)
    /\ sent' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, ack, workspace>>

Confirm ==
    /\ ~ack
    /\ sent \/ BrokenReadback
    /\ ack' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, workspace>>

Cleanup ==
    /\ ~workspace
    /\ verified /\ earlyAck /\ ((ack /\ vacant) \/ BrokenWorkspace)
    /\ workspace' = TRUE
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack>>

Next == Evidence \/ EarlyArchive \/ EarlyConfirm \/ Accept \/ Match \/ Drain \/ Detach \/ Leave \/ Archive \/ Confirm \/ Cleanup
     \/ (workspace /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Next)
EventuallyClean == verified ~> workspace
====
