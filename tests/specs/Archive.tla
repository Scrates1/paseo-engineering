---- MODULE Archive ----
\* One registered scout and one protected worker plus a bystander and a descendant.
\* After the last interference, identity and quiescence stabilize. Sends and durable
\* observations are distinct so a crash between them can delay confirmation.
\* Evidence includes explicit no-reuse. Checkout states model one bounded
\* interference after authorization: 0 unchanged, 1 unsafe, 2 restored.
\* Unsafe includes ignored output and index flags that hide working changes.
CONSTANTS BrokenRelease, BrokenDrift, BrokenEarly, BrokenGate, BrokenBinding, BrokenBusy, BrokenCascade, BrokenReadback, BrokenWorkspace
VARIABLES checkout, evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace
vars == <<checkout, evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>
Init == checkout = 0 /\ evidence = FALSE /\ earlySent = FALSE /\ earlyAck = FALSE /\ verified = FALSE /\ bound = FALSE /\ idle = FALSE /\ leaf = FALSE /\ vacant = FALSE /\ sent = FALSE /\ ack = FALSE /\ workspace = FALSE
TypeOK == checkout \in {0, 1, 2} /\ evidence \in BOOLEAN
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
EvidenceFirst == earlySent => evidence
ReleaseWithEvidence == verified => evidence
CheckoutProtected == workspace => checkout /= 1
FinalGate == sent => verified
SameDispatch == sent => bound
Quiescent == sent => idle
NoCascade == sent => leaf
Confirmed == (ack => sent) /\ (earlyAck => earlySent)
NoBypass == workspace => (vacant /\ ack /\ earlyAck)

Evidence ==
    /\ ~evidence
    /\ evidence' = TRUE
    /\ UNCHANGED <<checkout, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

EarlyArchive ==
    /\ ~earlySent
    /\ evidence \/ BrokenEarly
    /\ earlySent' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

EarlyConfirm ==
    /\ ~earlyAck
    /\ earlySent
    /\ earlyAck' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

Accept ==
    /\ ~verified
    /\ evidence \/ BrokenRelease
    /\ verified' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, bound, idle, leaf, vacant, sent, ack, workspace>>

Match ==
    /\ ~bound
    /\ bound' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, idle, leaf, vacant, sent, ack, workspace>>

Drain ==
    /\ ~idle
    /\ idle' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, bound, leaf, vacant, sent, ack, workspace>>

Detach ==
    /\ ~leaf
    /\ leaf' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, bound, idle, vacant, sent, ack, workspace>>

Leave ==
    /\ ~vacant
    /\ vacant' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, bound, idle, leaf, sent, ack, workspace>>

Archive ==
    /\ ~sent
    /\ (verified \/ BrokenGate) /\ (bound \/ BrokenBinding)
    /\ (idle \/ BrokenBusy) /\ (leaf \/ BrokenCascade)
    /\ sent' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, ack, workspace>>

Confirm ==
    /\ ~ack
    /\ sent \/ BrokenReadback
    /\ ack' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, workspace>>

Drift ==
    /\ verified /\ ~workspace /\ checkout = 0
    /\ checkout' = 1
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

Restore ==
    /\ checkout = 1
    /\ checkout' = 2
    /\ UNCHANGED <<evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack, workspace>>

Cleanup ==
    /\ checkout /= 1 \/ BrokenDrift
    /\ ~workspace
    /\ verified /\ earlyAck /\ ((ack /\ vacant) \/ BrokenWorkspace)
    /\ workspace' = TRUE
    /\ UNCHANGED <<checkout, evidence, earlySent, earlyAck, verified, bound, idle, leaf, vacant, sent, ack>>

Next == Evidence \/ EarlyArchive \/ EarlyConfirm \/ Accept \/ Match \/ Drain \/ Detach \/ Leave \/ Archive \/ Confirm \/ Drift \/ Restore \/ Cleanup
     \/ (workspace /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars
LiveSpec == Spec /\ WF_vars(Next)
EventuallyClean == verified ~> workspace
====
