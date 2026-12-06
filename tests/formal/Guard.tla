------------------------------- MODULE Guard -------------------------------
(***************************************************************************)
(* The guard: Job.run in src/unreel/model/guard.py runs one tool against   *)
(* the macOS kernel, and kill_orphans cleans up after a worker that was    *)
(* killed outright. One tool slot; the second, beside the words, is not    *)
(* here.                                                                   *)
(*                                                                         *)
(* What the kernel does, from xnu-12377.121.6 (macOS 26):                  *)
(* - An exit is three steps in this order. proc_prepareexit sets          *)
(*   P_REF_DEAD, so proc_find, and with it a kqueue registration           *)
(*   (filt_procattach), refuses the process; proc_exit posts NOTE_EXIT to  *)
(*   the knotes already attached; then it sets SZOMB, the first moment     *)
(*   waitid sees the exit. A tool run was measured losing 0.2 s there.     *)
(* - proc_find refuses our own unreaped child for nothing else once Popen  *)
(*   returns: P_REF_NEW is gone before fork returns, and an exec is        *)
(*   waited out inside proc_find.                                          *)
(* - A pid is handed out again only after the counter wraps at 99,999,     *)
(*   and never while a group of that id lives (forkproc), so pid G comes   *)
(*   back only while nothing of unreel is inside these functions.          *)
(* - A process keeps the turn's flock while it runs. The tool inherits it  *)
(*   (pass_fds); a process the tool starts holds it only if the tool lets  *)
(*   it inherit the fd.                                                    *)
(***************************************************************************)
EXTENDS TLC

CONSTANTS
    WaitAfterWake,    \* the exit wake is followed by a blocking waitid
    WaitWhenRefused,  \* a refused registration is followed by a blocking waitid
    StartTimeCheck,   \* _still_alive counts a recorded pid only with its start time
    WholeGroup,       \* _kill_group signals the whole group, not the leader alone
    OrphansAfterTurn  \* wait_for_turn runs kill_orphans also once it has the turn, take_turn too

Living == {"running", "dead", "posted", "zombie"}

(* --algorithm Guard
variables
    leader = "none",     \* the tool, leader of group G: none, running, dead, posted, zombie, reaped
    member = "none",     \* a process the tool started, in G: none, running, gone
    memberTurn = FALSE,  \* that process inherited the turn's fd
    knote = "none",      \* the one-shot exit wake: none, attached, fired, spent
    hasFile = FALSE,     \* .child of the slot
    recorded = {},       \* the tool processes .child names
    stranger = FALSE,    \* a later process holds pid G and leads a group G of its own
    workerDied = FALSE,
    lostWake = FALSE,
    strangerKilled = FALSE;

define
    Running(p) == IF p = "leader" THEN leader = "running" ELSE member = "running"
    \* _start_time answers for a process until it is reaped, a zombie too (proc_find_zombref).
    Alive(p) == IF p = "leader" THEN leader \in Living ELSE member = "running"
    Pid(p) == IF p = "leader" THEN "G" ELSE "M"
    \* proc_listpids(PROC_PGRP_ONLY, G): allproc, then zombproc.
    Listed == (IF stranger \/ leader \in Living THEN {"G"} ELSE {})
              \cup (IF member = "running" THEN {"M"} ELSE {})
    \* _still_alive: the recorded pids alive now, with their start time or by pid alone.
    StillAlive == {Pid(p) : p \in {q \in recorded :
                       Alive(q) \/ (~StartTimeCheck /\ q = "leader" /\ stranger)}}
    TurnHeld == leader = "running" \/ (member = "running" /\ memberTurn)
end define;

\* _kill_group, os.killpg(G, SIGKILL): every process in G starts its exit.
macro KillGroup() begin
    if stranger then
        strangerKilled := TRUE;
    else
        if leader = "running" then leader := "dead"; end if;
        if WholeGroup /\ member = "running" then member := "gone"; end if;
    end if;
end macro;

process worker = "worker"
variables exited = FALSE;
begin
Spawn:      \* subprocess.Popen(..., pass_fds=(self.turn_fd,), start_new_session=True)
    leader := "running";
Register:   \* exited_wakes.control([kevent(proc.pid, NOTE_EXIT)]), except ProcessLookupError
    if leader = "running" then
        knote := "attached";
        goto Record;
    elsif WaitWhenRefused then
        goto RefusedWait;
    else
        goto Record;
    end if;
RefusedWait:  \* os.waitid(WEXITED | WNOWAIT) under that except
    await leader = "zombie";
Record:     \* _started(proc.pid), the first write_json(machine.child_file(self.slot))
    hasFile := TRUE;
    recorded := {"leader"};
Check:      \* self.check(): stop, the job's time limit, called off; then limit_s
    either goto Finally; or skip; end either;
Waitid:     \* exited = os.waitid(WEXITED | WNOHANG | WNOWAIT)
    exited := leader = "zombie";
Sample:     \* _members into .child, the peak, the memory limit
    recorded := {p \in {"leader", "member"} : Alive(p)};
    either goto Finally; or skip; end either;
Decide:     \* if exited: break
    if exited then goto Finally; end if;
Watch:      \* if watch_says_end: break
    either goto Finally; or skip; end either;
Wait:       \* exited_wakes.control(None, 1, SAMPLE_S): the exit steps take milliseconds, a sample 0.2 s
    await knote = "fired" \/ ~(knote = "attached" /\ leader = "dead");
    if knote = "fired" then
        knote := "spent";
        if WaitAfterWake then goto WakeWait; else goto Check; end if;
    else
        if leader /= "running" then lostWake := TRUE; end if;
        goto Check;
    end if;
WakeWait:   \* os.waitid(WEXITED | WNOWAIT) after a wake
    await leader = "zombie";
    goto Check;
Finally:    \* finally: the last sample, then _kill_group(proc.pid), while the unreaped leader still names the group
    KillGroup();
Reap:       \* os.wait4(proc.pid, 0)
    await leader = "zombie";
    leader := "reaped";
Unlink:     \* machine.child_file(self.slot).unlink
    hasFile := FALSE;
    recorded := {};
end process;

\* After the worker: the next worker's wait_for_turn in job.py, machine.take_turn, or unreel stop.
process next = "next"
variables listed = {}, isStop = FALSE, hasTurn = FALSE;
begin
Start:      \* time passes
    await pc["worker"] = "Done";
    either isStop := TRUE; goto Read; or skip; end either;
TryTurn:    \* try_lock(machine.turn_file()), then kill_orphans() either way; held, sleep(1) and again.
            \* A turn given back to a live save is a held turn here: the live save is not modelled.
            \* take_turn runs kill_orphans once it has the turn, and refuses when it is held.
    if ~TurnHeld then
        hasTurn := TRUE;
        if ~OrphansAfterTurn then goto Done; end if;
    end if;
Read:       \* kill_orphans: read_json(file), FileNotFoundError; the worker it names is dead
    if ~hasFile then goto After; end if;
List:       \* members = _members(group)
    listed := Listed;
Kill:       \* _still_alive(child["members"]) & set(members), then _kill_group(group)
    if StillAlive \cap listed /= {} then KillGroup(); end if;
Forget:     \* file.unlink
    hasFile := FALSE;
After:      \* stop is done; the next worker has the turn, else sleeps and tries again
    if ~isStop /\ ~hasTurn then goto TryTurn; end if;
end process;

process kernel = "kernel"
begin
Kernel:
    while pc["worker"] /= "Done" \/ pc["next"] /= "Done" do
        either      \* exit1 to proc_prepareexit: proc_find refuses it from here
            await leader = "running";
            leader := "dead";
        or          \* proc_exit: NOTE_EXIT to the attached knotes
            await leader = "dead";
            leader := "posted";
            if knote = "attached" then knote := "fired"; end if;
        or          \* the zombie waitid sees
            await leader = "posted";
            leader := "zombie";
        or          \* launchd reaps the tool of a dead worker
            await leader = "zombie" /\ workerDied;
            leader := "reaped";
        or          \* the tool starts a process, which may inherit the turn's fd
            await leader = "running" /\ member = "none";
            member := "running";
            with fd \in BOOLEAN do memberTurn := fd; end with;
        or
            await member = "running";
            member := "gone";
        or          \* pid G comes round again, between unreel's steps only
            await ~stranger /\ workerDied /\ leader = "reaped" /\ member /= "running"
                  /\ pc["next"] = "Start";
            stranger := TRUE;
        end either;
    end while;
end process;
end algorithm; *)
\* BEGIN TRANSLATION
VARIABLES leader, member, memberTurn, knote, hasFile, recorded, stranger, 
          workerDied, lostWake, strangerKilled, pc

(* define statement *)
Running(p) == IF p = "leader" THEN leader = "running" ELSE member = "running"

Alive(p) == IF p = "leader" THEN leader \in Living ELSE member = "running"
Pid(p) == IF p = "leader" THEN "G" ELSE "M"

Listed == (IF stranger \/ leader \in Living THEN {"G"} ELSE {})
          \cup (IF member = "running" THEN {"M"} ELSE {})

StillAlive == {Pid(p) : p \in {q \in recorded :
                   Alive(q) \/ (~StartTimeCheck /\ q = "leader" /\ stranger)}}
TurnHeld == leader = "running" \/ (member = "running" /\ memberTurn)

VARIABLES exited, listed, isStop, hasTurn

vars == << leader, member, memberTurn, knote, hasFile, recorded, stranger, 
           workerDied, lostWake, strangerKilled, pc, exited, listed, isStop, 
           hasTurn >>

ProcSet == {"worker"} \cup {"next"} \cup {"kernel"}

Init == (* Global variables *)
        /\ leader = "none"
        /\ member = "none"
        /\ memberTurn = FALSE
        /\ knote = "none"
        /\ hasFile = FALSE
        /\ recorded = {}
        /\ stranger = FALSE
        /\ workerDied = FALSE
        /\ lostWake = FALSE
        /\ strangerKilled = FALSE
        (* Process worker *)
        /\ exited = FALSE
        (* Process next *)
        /\ listed = {}
        /\ isStop = FALSE
        /\ hasTurn = FALSE
        /\ pc = [self \in ProcSet |-> CASE self = "worker" -> "Spawn"
                                        [] self = "next" -> "Start"
                                        [] self = "kernel" -> "Kernel"]

Spawn == /\ pc["worker"] = "Spawn"
         /\ leader' = "running"
         /\ pc' = [pc EXCEPT !["worker"] = "Register"]
         /\ UNCHANGED << member, memberTurn, knote, hasFile, recorded, 
                         stranger, workerDied, lostWake, strangerKilled, 
                         exited, listed, isStop, hasTurn >>

Register == /\ pc["worker"] = "Register"
            /\ IF leader = "running"
                  THEN /\ knote' = "attached"
                       /\ pc' = [pc EXCEPT !["worker"] = "Record"]
                  ELSE /\ IF WaitWhenRefused
                             THEN /\ pc' = [pc EXCEPT !["worker"] = "RefusedWait"]
                             ELSE /\ pc' = [pc EXCEPT !["worker"] = "Record"]
                       /\ knote' = knote
            /\ UNCHANGED << leader, member, memberTurn, hasFile, recorded, 
                            stranger, workerDied, lostWake, strangerKilled, 
                            exited, listed, isStop, hasTurn >>

RefusedWait == /\ pc["worker"] = "RefusedWait"
               /\ leader = "zombie"
               /\ pc' = [pc EXCEPT !["worker"] = "Record"]
               /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, 
                               recorded, stranger, workerDied, lostWake, 
                               strangerKilled, exited, listed, isStop, hasTurn >>

Record == /\ pc["worker"] = "Record"
          /\ hasFile' = TRUE
          /\ recorded' = {"leader"}
          /\ pc' = [pc EXCEPT !["worker"] = "Check"]
          /\ UNCHANGED << leader, member, memberTurn, knote, stranger, 
                          workerDied, lostWake, strangerKilled, exited, listed, 
                          isStop, hasTurn >>

Check == /\ pc["worker"] = "Check"
         /\ \/ /\ pc' = [pc EXCEPT !["worker"] = "Finally"]
            \/ /\ TRUE
               /\ pc' = [pc EXCEPT !["worker"] = "Waitid"]
         /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                         stranger, workerDied, lostWake, strangerKilled, 
                         exited, listed, isStop, hasTurn >>

Waitid == /\ pc["worker"] = "Waitid"
          /\ exited' = (leader = "zombie")
          /\ pc' = [pc EXCEPT !["worker"] = "Sample"]
          /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                          stranger, workerDied, lostWake, strangerKilled, 
                          listed, isStop, hasTurn >>

Sample == /\ pc["worker"] = "Sample"
          /\ recorded' = {p \in {"leader", "member"} : Alive(p)}
          /\ \/ /\ pc' = [pc EXCEPT !["worker"] = "Finally"]
             \/ /\ TRUE
                /\ pc' = [pc EXCEPT !["worker"] = "Decide"]
          /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, stranger, 
                          workerDied, lostWake, strangerKilled, exited, listed, 
                          isStop, hasTurn >>

Decide == /\ pc["worker"] = "Decide"
          /\ IF exited
                THEN /\ pc' = [pc EXCEPT !["worker"] = "Finally"]
                ELSE /\ pc' = [pc EXCEPT !["worker"] = "Watch"]
          /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                          stranger, workerDied, lostWake, strangerKilled, 
                          exited, listed, isStop, hasTurn >>

Watch == /\ pc["worker"] = "Watch"
         /\ \/ /\ pc' = [pc EXCEPT !["worker"] = "Finally"]
            \/ /\ TRUE
               /\ pc' = [pc EXCEPT !["worker"] = "Wait"]
         /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                         stranger, workerDied, lostWake, strangerKilled, 
                         exited, listed, isStop, hasTurn >>

Wait == /\ pc["worker"] = "Wait"
        /\ knote = "fired" \/ ~(knote = "attached" /\ leader = "dead")
        /\ IF knote = "fired"
              THEN /\ knote' = "spent"
                   /\ IF WaitAfterWake
                         THEN /\ pc' = [pc EXCEPT !["worker"] = "WakeWait"]
                         ELSE /\ pc' = [pc EXCEPT !["worker"] = "Check"]
                   /\ UNCHANGED lostWake
              ELSE /\ IF leader /= "running"
                         THEN /\ lostWake' = TRUE
                         ELSE /\ TRUE
                              /\ UNCHANGED lostWake
                   /\ pc' = [pc EXCEPT !["worker"] = "Check"]
                   /\ knote' = knote
        /\ UNCHANGED << leader, member, memberTurn, hasFile, recorded, 
                        stranger, workerDied, strangerKilled, exited, listed, 
                        isStop, hasTurn >>

WakeWait == /\ pc["worker"] = "WakeWait"
            /\ leader = "zombie"
            /\ pc' = [pc EXCEPT !["worker"] = "Check"]
            /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, 
                            recorded, stranger, workerDied, lostWake, 
                            strangerKilled, exited, listed, isStop, hasTurn >>

Finally == /\ pc["worker"] = "Finally"
           /\ IF stranger
                 THEN /\ strangerKilled' = TRUE
                      /\ UNCHANGED << leader, member >>
                 ELSE /\ IF leader = "running"
                            THEN /\ leader' = "dead"
                            ELSE /\ TRUE
                                 /\ UNCHANGED leader
                      /\ IF WholeGroup /\ member = "running"
                            THEN /\ member' = "gone"
                            ELSE /\ TRUE
                                 /\ UNCHANGED member
                      /\ UNCHANGED strangerKilled
           /\ pc' = [pc EXCEPT !["worker"] = "Reap"]
           /\ UNCHANGED << memberTurn, knote, hasFile, recorded, stranger, 
                           workerDied, lostWake, exited, listed, isStop, 
                           hasTurn >>

Reap == /\ pc["worker"] = "Reap"
        /\ leader = "zombie"
        /\ leader' = "reaped"
        /\ pc' = [pc EXCEPT !["worker"] = "Unlink"]
        /\ UNCHANGED << member, memberTurn, knote, hasFile, recorded, stranger, 
                        workerDied, lostWake, strangerKilled, exited, listed, 
                        isStop, hasTurn >>

Unlink == /\ pc["worker"] = "Unlink"
          /\ hasFile' = FALSE
          /\ recorded' = {}
          /\ pc' = [pc EXCEPT !["worker"] = "Done"]
          /\ UNCHANGED << leader, member, memberTurn, knote, stranger, 
                          workerDied, lostWake, strangerKilled, exited, listed, 
                          isStop, hasTurn >>

worker == Spawn \/ Register \/ RefusedWait \/ Record \/ Check \/ Waitid
             \/ Sample \/ Decide \/ Watch \/ Wait \/ WakeWait \/ Finally
             \/ Reap \/ Unlink

Start == /\ pc["next"] = "Start"
         /\ pc["worker"] = "Done"
         /\ \/ /\ isStop' = TRUE
               /\ pc' = [pc EXCEPT !["next"] = "Read"]
            \/ /\ TRUE
               /\ pc' = [pc EXCEPT !["next"] = "TryTurn"]
               /\ UNCHANGED isStop
         /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                         stranger, workerDied, lostWake, strangerKilled, 
                         exited, listed, hasTurn >>

TryTurn == /\ pc["next"] = "TryTurn"
           /\ IF ~TurnHeld
                 THEN /\ hasTurn' = TRUE
                      /\ IF ~OrphansAfterTurn
                            THEN /\ pc' = [pc EXCEPT !["next"] = "Done"]
                            ELSE /\ pc' = [pc EXCEPT !["next"] = "Read"]
                 ELSE /\ pc' = [pc EXCEPT !["next"] = "Read"]
                      /\ UNCHANGED hasTurn
           /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, 
                           recorded, stranger, workerDied, lostWake, 
                           strangerKilled, exited, listed, isStop >>

Read == /\ pc["next"] = "Read"
        /\ IF ~hasFile
              THEN /\ pc' = [pc EXCEPT !["next"] = "After"]
              ELSE /\ pc' = [pc EXCEPT !["next"] = "List"]
        /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                        stranger, workerDied, lostWake, strangerKilled, exited, 
                        listed, isStop, hasTurn >>

List == /\ pc["next"] = "List"
        /\ listed' = Listed
        /\ pc' = [pc EXCEPT !["next"] = "Kill"]
        /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                        stranger, workerDied, lostWake, strangerKilled, exited, 
                        isStop, hasTurn >>

Kill == /\ pc["next"] = "Kill"
        /\ IF StillAlive \cap listed /= {}
              THEN /\ IF stranger
                         THEN /\ strangerKilled' = TRUE
                              /\ UNCHANGED << leader, member >>
                         ELSE /\ IF leader = "running"
                                    THEN /\ leader' = "dead"
                                    ELSE /\ TRUE
                                         /\ UNCHANGED leader
                              /\ IF WholeGroup /\ member = "running"
                                    THEN /\ member' = "gone"
                                    ELSE /\ TRUE
                                         /\ UNCHANGED member
                              /\ UNCHANGED strangerKilled
              ELSE /\ TRUE
                   /\ UNCHANGED << leader, member, strangerKilled >>
        /\ pc' = [pc EXCEPT !["next"] = "Forget"]
        /\ UNCHANGED << memberTurn, knote, hasFile, recorded, stranger, 
                        workerDied, lostWake, exited, listed, isStop, hasTurn >>

Forget == /\ pc["next"] = "Forget"
          /\ hasFile' = FALSE
          /\ pc' = [pc EXCEPT !["next"] = "After"]
          /\ UNCHANGED << leader, member, memberTurn, knote, recorded, 
                          stranger, workerDied, lostWake, strangerKilled, 
                          exited, listed, isStop, hasTurn >>

After == /\ pc["next"] = "After"
         /\ IF ~isStop /\ ~hasTurn
               THEN /\ pc' = [pc EXCEPT !["next"] = "TryTurn"]
               ELSE /\ pc' = [pc EXCEPT !["next"] = "Done"]
         /\ UNCHANGED << leader, member, memberTurn, knote, hasFile, recorded, 
                         stranger, workerDied, lostWake, strangerKilled, 
                         exited, listed, isStop, hasTurn >>

next == Start \/ TryTurn \/ Read \/ List \/ Kill \/ Forget \/ After

Kernel == /\ pc["kernel"] = "Kernel"
          /\ IF pc["worker"] /= "Done" \/ pc["next"] /= "Done"
                THEN /\ \/ /\ leader = "running"
                           /\ leader' = "dead"
                           /\ UNCHANGED <<member, memberTurn, knote, stranger>>
                        \/ /\ leader = "dead"
                           /\ leader' = "posted"
                           /\ IF knote = "attached"
                                 THEN /\ knote' = "fired"
                                 ELSE /\ TRUE
                                      /\ knote' = knote
                           /\ UNCHANGED <<member, memberTurn, stranger>>
                        \/ /\ leader = "posted"
                           /\ leader' = "zombie"
                           /\ UNCHANGED <<member, memberTurn, knote, stranger>>
                        \/ /\ leader = "zombie" /\ workerDied
                           /\ leader' = "reaped"
                           /\ UNCHANGED <<member, memberTurn, knote, stranger>>
                        \/ /\ leader = "running" /\ member = "none"
                           /\ member' = "running"
                           /\ \E fd \in BOOLEAN:
                                memberTurn' = fd
                           /\ UNCHANGED <<leader, knote, stranger>>
                        \/ /\ member = "running"
                           /\ member' = "gone"
                           /\ UNCHANGED <<leader, memberTurn, knote, stranger>>
                        \/ /\ ~stranger /\ workerDied /\ leader = "reaped" /\ member /= "running"
                              /\ pc["next"] = "Start"
                           /\ stranger' = TRUE
                           /\ UNCHANGED <<leader, member, memberTurn, knote>>
                     /\ pc' = [pc EXCEPT !["kernel"] = "Kernel"]
                ELSE /\ pc' = [pc EXCEPT !["kernel"] = "Done"]
                     /\ UNCHANGED << leader, member, memberTurn, knote, 
                                     stranger >>
          /\ UNCHANGED << hasFile, recorded, workerDied, lostWake, 
                          strangerKilled, exited, listed, isStop, hasTurn >>

kernel == Kernel

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == /\ \A self \in ProcSet: pc[self] = "Done"
               /\ UNCHANGED vars

Next == worker \/ next \/ kernel
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(\A self \in ProcSet: pc[self] = "Done")

\* END TRANSLATION

\* SIGKILL, or the Mac's memory killer: no finally runs, the kqueue closes with the worker.
WorkerDies ==
    /\ pc["worker"] /= "Done"
    /\ pc' = [pc EXCEPT !["worker"] = "Done"]
    /\ workerDied' = TRUE
    /\ knote' = "none"
    /\ UNCHANGED <<leader, member, memberTurn, hasFile, recorded, stranger, lostWake, strangerKilled, exited, listed, isStop, hasTurn>>

GuardSpec == Init /\ [][Next \/ WorkerDies]_vars

(* A tool that has exited is never waited on for a full sample. *)
NoLostWake == ~lostWake

(* When Job.run returns or raises, no process of its tool is left. *)
ToolEndsWithRun ==
    (pc["worker"] = "Done" /\ ~workerDied) => leader = "reaped" /\ member /= "running"

(* kill_orphans never kills a group that is not the tool's. *)
NoStrangerKilled == ~strangerKilled

(* After a worker is killed outright, kill_orphans ends every tool process .child names. *)
RecordedOrphanEnds ==
    (pc["next"] = "Done" /\ workerDied) => \A p \in recorded : ~Running(p)

(* Not promised: a tool process .child never named, see the formal-checks skill. *)
OrphanEnds ==
    (pc["next"] = "Done" /\ workerDied) => ~Running("leader") /\ ~Running("member")
=============================================================================
