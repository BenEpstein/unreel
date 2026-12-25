-------------------------------- MODULE Turn --------------------------------
(***************************************************************************)
(* The turn and the queue: cli.request admits a request and starts its     *)
(* worker, job.work waits for the turn in wait_for_turn and runs the job,  *)
(* machine.take_turn takes the turn now for setup, update, verify.py       *)
(* guarded and fresh_mac, job.stop ends the live library's workers, and    *)
(* show, list and status fail a record whose worker died.                  *)
(*                                                                         *)
(* Every lock is a flock, which the kernel drops when its process dies. A  *)
(* worker inherits its request's record lock (pass_fds), and a tool its    *)
(* job's turn: a tool left running by a killed worker holds the turn until *)
(* it ends, or never, or kill_orphans ends it. A process that tool starts  *)
(* without the fd is the guard spec's. One process at most is killed.      *)
(*                                                                         *)
(* Requests 1 and 2 are for record A of the live library, which starts     *)
(* failed; request 3 is for record B of a scratch library, which is new.   *)
(* Each runs once.                                                         *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets, TLC

CONSTANTS
    Req,                 \* the requests
    Max,                 \* max_waiting
    PassLock,            \* _start_worker passes the record lock to the worker
    AwaitAnnounce,       \* _start_worker waits until the worker announces itself
    LiveNeverYields,     \* wait_for_turn: live_save() is None for a job of the live library
    LiveFirst,           \* ...a job of another library does not take the turn while a live save waits
    LiveRecheck,         \* ...and gives it back if a live save waits once it has it
    OrphansWhileWaiting, \* ...runs kill_orphans each time round, not only once the turn is its own
    ToolHoldsTurn,       \* Job.run passes the turn's fd to the tool
    TakeLooks,           \* take_turn refuses while a job waits
    TakeAdmits,          \* ...and looks under machine.admitting()
    StopProbes,          \* stop also waits for each record whose lock is held
    Checks,               \* the checks of record A for a dead worker, by show, list, status or a read that waits
    CheckLocks,           \* fail_if_worker_died fails a record only with its lock had
    CheckAgain            \* ...and only if it still runs once the lock is had

ASSUME Req \subseteq {1, 2, 3} /\ Max \in Nat \ {0}

Records == {"A", "B"}
Rec(r) == IF r = 3 THEN "B" ELSE "A"
Live(rec) == rec = "A"
W(r) == r + 10
ReqOf(w) == w - 10
Workers == {W(r) : r \in Req}
RecW(w) == Rec(ReqOf(w))
StopId == 20
TakeId == 30

(* --algorithm Turn
variables
    status = [rec \in Records |-> IF rec = "A" THEN "failed" ELSE "none"],
    rlock = [rec \in Records |-> {}],      \* who holds the record's lock file
    admitter = {},                         \* who holds machine.admitting()
    turn = {},                             \* who holds machine.turn_file()
    orphan = FALSE,
    run = [w \in Workers |-> "none"],      \* the run file a worker announced: none, waiting, job
    spawned = [w \in Workers |-> FALSE],
    killed = FALSE,
    asked = {},                            \* sent SIGTERM by stop
    cutShort = {},
    liveSkipped = FALSE,
    crashedLie = FALSE,
    endLost = FALSE,
    tookAhead = FALSE;

define
    Alive(w) == spawned[w] /\ pc[w] /= "Done"
    Waiting == {w \in Workers : run[w] = "waiting"}
    TurnFree == turn = {} /\ ~(orphan /\ ToolHoldsTurn)
    Yields(w) == ~(LiveNeverYields /\ Live(RecW(w))) /\ \E v \in Waiting : Live(RecW(v))
    Admitted == {r \in Req : pc[r] \in {"Update", "Start", "Announced"}}
end define;

\* kill_orphans(): the tool a killed worker left
macro KillOrphans(now) begin
    if now then orphan := FALSE; end if;
end macro;

process request \in Req
begin
Lock:       \* lock = try_lock(record.lock_file), else already_running while the record runs, else try again
    if rlock[Rec(self)] = {} then
        rlock[Rec(self)] := {self};
    elsif status[Rec(self)] = "running" then
        goto Done;
    else
        goto Lock;
    end if;
Admit:      \* with machine.admitting(): admit(previous, ...), then _refuse_past_caps
    await admitter = {};
    admitter := {self};
    if status[Rec(self)] = "done" then
        goto Release;
    elsif status[Rec(self)] = "running" then
        status[Rec(self)] := "failed";
        if \E w \in Workers : Alive(w) /\ RecW(w) = Rec(self) then crashedLie := TRUE; end if;
        goto Release;
    elsif Cardinality(Waiting) >= Max then
        goto Release;
    end if;
Update:     \* record.update(status)
    status[Rec(self)] := "running";
Start:      \* _start_worker: subprocess.Popen(..., pass_fds=(record_lock,))
    spawned[W(self)] := TRUE;
    if PassLock then rlock[Rec(self)] := rlock[Rec(self)] \cup {W(self)}; end if;
Announced:  \* while worker.poll() is None and it has not announced itself
    await ~AwaitAnnounce \/ run[W(self)] /= "none" \/ ~Alive(W(self));
Release:    \* the admitting() block ends, then os.close(lock)
    admitter := {};
    rlock[Rec(self)] := rlock[Rec(self)] \ {self};
end process;

process worker \in Workers
variables liveAtTake = {}, forgetting = "none";
begin
Spawned:
    await spawned[self] \/ pc[ReqOf(self)] = "Done";
    if ~spawned[self] then goto Done; end if;
Announce:   \* stop_on_sigterm(), announce("waiting"): stop signals only announced runs
    run[self] := "waiting";
LiveCheck:  \* wait_for_turn: raise_if_stopped(), then save = live_save(), None for a job of the live library
    if self \in asked then
        goto Stopped;
    elsif LiveFirst /\ Yields(self) then
        KillOrphans(OrphansWhileWaiting);
        goto LiveCheck;
    end if;
TryTurn:    \* fd = try_lock(machine.turn_file()), else kill_orphans() and sleep(1)
    if TurnFree then
        turn := {self};
        liveAtTake := {w \in Waiting : Live(RecW(w))};
    else
        KillOrphans(OrphansWhileWaiting);
        goto LiveCheck;
    end if;
Recheck:    \* a live save can announce itself between the look and the lock: os.close(fd); then kill_orphans()
    if LiveRecheck /\ Yields(self) then
        turn := turn \ {self};
        KillOrphans(OrphansWhileWaiting);
        goto LiveCheck;
    else
        KillOrphans(TRUE);
    end if;
Between:    \* the announce("waiting") block ends
    if ~Live(RecW(self)) /\ \E w \in liveAtTake : run[w] = "waiting" then liveSkipped := TRUE; end if;
    run[self] := "none";
Job:        \* announce("job")
    run[self] := "job";
Forget:     \* forget_unread, then Record.forget: try_lock(lock_file) of another record read longer ago than keep_days, or none
    with rec \in Records \ {RecW(self)} do
        either
            skip;
        or
            if rlock[rec] = {} /\ status[rec] \notin {"none", "forgotten"} then
                rlock[rec] := {self};
                forgetting := rec;
            end if;
        end either;
    end with;
Forgot:     \* Record.forget: its status forgotten, which admit takes as no record, then os.close(lock)
    if forgetting /= "none" then
        status[forgetting] := "forgotten";
        rlock[forgetting] := rlock[forgetting] \ {self};
    end if;
Pipeline:   \* the tools run, each holding the turn's fd; Job.check() raises stopped once stop asked
    if self \in asked then
        status[RecW(self)] := "failed";
    else
        either status[RecW(self)] := "done"; or status[RecW(self)] := "failed"; end either;
    end if;
    goto Exit;
Stopped:    \* record.fail(stopped)
    status[RecW(self)] := "failed";
Exit:       \* the process ends: its run file, the turn and the record lock go with it
    run[self] := "none";
    turn := turn \ {self};
    rlock[RecW(self)] := rlock[RecW(self)] \ {self};
end process;

\* machine.take_turn: setup, update, verify.py guarded, fresh_mac.
process take = TakeId
begin
TakeLock:   \* try_lock(turn_file())
    if TurnFree then turn := {TakeId}; else goto Done; end if;
TakeOrphans: \* kill_orphans()
    KillOrphans(TRUE);
TakeAdmit:  \* with admitting()
    if TakeAdmits then
        await admitter = {};
        admitter := {TakeId};
    end if;
TakeLook:   \* waiting = alive_runs("waiting"): one waits, os.close(lock) and refuse
    admitter := admitter \ {TakeId};
    if TakeLooks /\ Waiting /= {} then
        turn := {};
        goto Done;
    elsif Waiting /= {} \/ Admitted /= {} then
        tookAhead := TRUE;
    end if;
TakeEnd:    \* the command's work done, os.close(lock)
    turn := {};
end process;

\* unreel stop, from the live library.
process stopper = StopId
variables found = {};
begin
Begin:
    found := {w \in Workers : Alive(w) /\ Live(RecW(w))};
Look:       \* alive_runs("waiting", "job", "benchmark"), is_locked(r.lock_file) of each record with a status, then
            \* os.kill(pid, SIGTERM) for each run not yet signalled; neither, the loop ends
    if \/ \E w \in Workers : run[w] /= "none" /\ Live(RecW(w))
       \/ StopProbes /\ \E rec \in Records : Live(rec) /\ status[rec] /= "none" /\ rlock[rec] /= {}
    then
        asked := asked \cup {w \in Workers : run[w] /= "none" /\ Live(RecW(w))};
        goto Look;
    end if;
End:
    KillOrphans(TRUE);
end process;

\* Record.fail_if_worker_died, from show, list, status and a read that waits.
process checker \in Checks
begin
CheckState:  \* status = self.status()
    if status["A"] /= "running" then goto Done; end if;
CheckLock:   \* try_lock(lock_file), else its worker lives
    if ~CheckLocks then
        skip;
    elsif rlock["A"] = {} then
        rlock["A"] := {self};
    else
        goto Done;
    end if;
Settle:     \* status = self.status(): still running, crash()
    if status["A"] = "running" \/ ~CheckAgain then
        if \E w \in Workers : Alive(w) /\ RecW(w) = "A" then crashedLie := TRUE; end if;
        if status["A"] /= "running" then endLost := TRUE; end if;
        status["A"] := "failed";
    end if;
Settled:    \* os.close(lock)
    rlock["A"] := rlock["A"] \ {self};
end process;
end algorithm; *)
\* BEGIN TRANSLATION
VARIABLES status, rlock, admitter, turn, orphan, run, spawned, killed, asked, 
          cutShort, liveSkipped, crashedLie, endLost, tookAhead, pc

(* define statement *)
Alive(w) == spawned[w] /\ pc[w] /= "Done"
Waiting == {w \in Workers : run[w] = "waiting"}
TurnFree == turn = {} /\ ~(orphan /\ ToolHoldsTurn)
Yields(w) == ~(LiveNeverYields /\ Live(RecW(w))) /\ \E v \in Waiting : Live(RecW(v))
Admitted == {r \in Req : pc[r] \in {"Update", "Start", "Announced"}}

VARIABLES liveAtTake, forgetting, found

vars == << status, rlock, admitter, turn, orphan, run, spawned, killed, asked, 
           cutShort, liveSkipped, crashedLie, endLost, tookAhead, pc, 
           liveAtTake, forgetting, found >>

ProcSet == (Req) \cup (Workers) \cup {TakeId} \cup {StopId} \cup (Checks)

Init == (* Global variables *)
        /\ status = [rec \in Records |-> IF rec = "A" THEN "failed" ELSE "none"]
        /\ rlock = [rec \in Records |-> {}]
        /\ admitter = {}
        /\ turn = {}
        /\ orphan = FALSE
        /\ run = [w \in Workers |-> "none"]
        /\ spawned = [w \in Workers |-> FALSE]
        /\ killed = FALSE
        /\ asked = {}
        /\ cutShort = {}
        /\ liveSkipped = FALSE
        /\ crashedLie = FALSE
        /\ endLost = FALSE
        /\ tookAhead = FALSE
        (* Process worker *)
        /\ liveAtTake = [self \in Workers |-> {}]
        /\ forgetting = [self \in Workers |-> "none"]
        (* Process stopper *)
        /\ found = {}
        /\ pc = [self \in ProcSet |-> CASE self \in Req -> "Lock"
                                        [] self \in Workers -> "Spawned"
                                        [] self = TakeId -> "TakeLock"
                                        [] self = StopId -> "Begin"
                                        [] self \in Checks -> "CheckState"]

Lock(self) == /\ pc[self] = "Lock"
              /\ IF rlock[Rec(self)] = {}
                    THEN /\ rlock' = [rlock EXCEPT ![Rec(self)] = {self}]
                         /\ pc' = [pc EXCEPT ![self] = "Admit"]
                    ELSE /\ IF status[Rec(self)] = "running"
                               THEN /\ pc' = [pc EXCEPT ![self] = "Done"]
                               ELSE /\ pc' = [pc EXCEPT ![self] = "Lock"]
                         /\ rlock' = rlock
              /\ UNCHANGED << status, admitter, turn, orphan, run, spawned, 
                              killed, asked, cutShort, liveSkipped, crashedLie, 
                              endLost, tookAhead, liveAtTake, forgetting, 
                              found >>

Admit(self) == /\ pc[self] = "Admit"
               /\ admitter = {}
               /\ admitter' = {self}
               /\ IF status[Rec(self)] = "done"
                     THEN /\ pc' = [pc EXCEPT ![self] = "Release"]
                          /\ UNCHANGED << status, crashedLie >>
                     ELSE /\ IF status[Rec(self)] = "running"
                                THEN /\ status' = [status EXCEPT ![Rec(self)] = "failed"]
                                     /\ IF \E w \in Workers : Alive(w) /\ RecW(w) = Rec(self)
                                           THEN /\ crashedLie' = TRUE
                                           ELSE /\ TRUE
                                                /\ UNCHANGED crashedLie
                                     /\ pc' = [pc EXCEPT ![self] = "Release"]
                                ELSE /\ IF Cardinality(Waiting) >= Max
                                           THEN /\ pc' = [pc EXCEPT ![self] = "Release"]
                                           ELSE /\ pc' = [pc EXCEPT ![self] = "Update"]
                                     /\ UNCHANGED << status, crashedLie >>
               /\ UNCHANGED << rlock, turn, orphan, run, spawned, killed, 
                               asked, cutShort, liveSkipped, endLost, 
                               tookAhead, liveAtTake, forgetting, found >>

Update(self) == /\ pc[self] = "Update"
                /\ status' = [status EXCEPT ![Rec(self)] = "running"]
                /\ pc' = [pc EXCEPT ![self] = "Start"]
                /\ UNCHANGED << rlock, admitter, turn, orphan, run, spawned, 
                                killed, asked, cutShort, liveSkipped, 
                                crashedLie, endLost, tookAhead, liveAtTake, 
                                forgetting, found >>

Start(self) == /\ pc[self] = "Start"
               /\ spawned' = [spawned EXCEPT ![W(self)] = TRUE]
               /\ IF PassLock
                     THEN /\ rlock' = [rlock EXCEPT ![Rec(self)] = rlock[Rec(self)] \cup {W(self)}]
                     ELSE /\ TRUE
                          /\ rlock' = rlock
               /\ pc' = [pc EXCEPT ![self] = "Announced"]
               /\ UNCHANGED << status, admitter, turn, orphan, run, killed, 
                               asked, cutShort, liveSkipped, crashedLie, 
                               endLost, tookAhead, liveAtTake, forgetting, 
                               found >>

Announced(self) == /\ pc[self] = "Announced"
                   /\ ~AwaitAnnounce \/ run[W(self)] /= "none" \/ ~Alive(W(self))
                   /\ pc' = [pc EXCEPT ![self] = "Release"]
                   /\ UNCHANGED << status, rlock, admitter, turn, orphan, run, 
                                   spawned, killed, asked, cutShort, 
                                   liveSkipped, crashedLie, endLost, tookAhead, 
                                   liveAtTake, forgetting, found >>

Release(self) == /\ pc[self] = "Release"
                 /\ admitter' = {}
                 /\ rlock' = [rlock EXCEPT ![Rec(self)] = rlock[Rec(self)] \ {self}]
                 /\ pc' = [pc EXCEPT ![self] = "Done"]
                 /\ UNCHANGED << status, turn, orphan, run, spawned, killed, 
                                 asked, cutShort, liveSkipped, crashedLie, 
                                 endLost, tookAhead, liveAtTake, forgetting, 
                                 found >>

request(self) == Lock(self) \/ Admit(self) \/ Update(self) \/ Start(self)
                    \/ Announced(self) \/ Release(self)

Spawned(self) == /\ pc[self] = "Spawned"
                 /\ spawned[self] \/ pc[ReqOf(self)] = "Done"
                 /\ IF ~spawned[self]
                       THEN /\ pc' = [pc EXCEPT ![self] = "Done"]
                       ELSE /\ pc' = [pc EXCEPT ![self] = "Announce"]
                 /\ UNCHANGED << status, rlock, admitter, turn, orphan, run, 
                                 spawned, killed, asked, cutShort, liveSkipped, 
                                 crashedLie, endLost, tookAhead, liveAtTake, 
                                 forgetting, found >>

Announce(self) == /\ pc[self] = "Announce"
                  /\ run' = [run EXCEPT ![self] = "waiting"]
                  /\ pc' = [pc EXCEPT ![self] = "LiveCheck"]
                  /\ UNCHANGED << status, rlock, admitter, turn, orphan, 
                                  spawned, killed, asked, cutShort, 
                                  liveSkipped, crashedLie, endLost, tookAhead, 
                                  liveAtTake, forgetting, found >>

LiveCheck(self) == /\ pc[self] = "LiveCheck"
                   /\ IF self \in asked
                         THEN /\ pc' = [pc EXCEPT ![self] = "Stopped"]
                              /\ UNCHANGED orphan
                         ELSE /\ IF LiveFirst /\ Yields(self)
                                    THEN /\ IF OrphansWhileWaiting
                                               THEN /\ orphan' = FALSE
                                               ELSE /\ TRUE
                                                    /\ UNCHANGED orphan
                                         /\ pc' = [pc EXCEPT ![self] = "LiveCheck"]
                                    ELSE /\ pc' = [pc EXCEPT ![self] = "TryTurn"]
                                         /\ UNCHANGED orphan
                   /\ UNCHANGED << status, rlock, admitter, turn, run, spawned, 
                                   killed, asked, cutShort, liveSkipped, 
                                   crashedLie, endLost, tookAhead, liveAtTake, 
                                   forgetting, found >>

TryTurn(self) == /\ pc[self] = "TryTurn"
                 /\ IF TurnFree
                       THEN /\ turn' = {self}
                            /\ liveAtTake' = [liveAtTake EXCEPT ![self] = {w \in Waiting : Live(RecW(w))}]
                            /\ pc' = [pc EXCEPT ![self] = "Recheck"]
                            /\ UNCHANGED orphan
                       ELSE /\ IF OrphansWhileWaiting
                                  THEN /\ orphan' = FALSE
                                  ELSE /\ TRUE
                                       /\ UNCHANGED orphan
                            /\ pc' = [pc EXCEPT ![self] = "LiveCheck"]
                            /\ UNCHANGED << turn, liveAtTake >>
                 /\ UNCHANGED << status, rlock, admitter, run, spawned, killed, 
                                 asked, cutShort, liveSkipped, crashedLie, 
                                 endLost, tookAhead, forgetting, found >>

Recheck(self) == /\ pc[self] = "Recheck"
                 /\ IF LiveRecheck /\ Yields(self)
                       THEN /\ turn' = turn \ {self}
                            /\ IF OrphansWhileWaiting
                                  THEN /\ orphan' = FALSE
                                  ELSE /\ TRUE
                                       /\ UNCHANGED orphan
                            /\ pc' = [pc EXCEPT ![self] = "LiveCheck"]
                       ELSE /\ IF TRUE
                                  THEN /\ orphan' = FALSE
                                  ELSE /\ TRUE
                                       /\ UNCHANGED orphan
                            /\ pc' = [pc EXCEPT ![self] = "Between"]
                            /\ turn' = turn
                 /\ UNCHANGED << status, rlock, admitter, run, spawned, killed, 
                                 asked, cutShort, liveSkipped, crashedLie, 
                                 endLost, tookAhead, liveAtTake, forgetting, 
                                 found >>

Between(self) == /\ pc[self] = "Between"
                 /\ IF ~Live(RecW(self)) /\ \E w \in liveAtTake[self] : run[w] = "waiting"
                       THEN /\ liveSkipped' = TRUE
                       ELSE /\ TRUE
                            /\ UNCHANGED liveSkipped
                 /\ run' = [run EXCEPT ![self] = "none"]
                 /\ pc' = [pc EXCEPT ![self] = "Job"]
                 /\ UNCHANGED << status, rlock, admitter, turn, orphan, 
                                 spawned, killed, asked, cutShort, crashedLie, 
                                 endLost, tookAhead, liveAtTake, forgetting, 
                                 found >>

Job(self) == /\ pc[self] = "Job"
             /\ run' = [run EXCEPT ![self] = "job"]
             /\ pc' = [pc EXCEPT ![self] = "Forget"]
             /\ UNCHANGED << status, rlock, admitter, turn, orphan, spawned, 
                             killed, asked, cutShort, liveSkipped, crashedLie, 
                             endLost, tookAhead, liveAtTake, forgetting, found >>

Forget(self) == /\ pc[self] = "Forget"
                /\ \E rec \in Records \ {RecW(self)}:
                     \/ /\ TRUE
                        /\ UNCHANGED <<rlock, forgetting>>
                     \/ /\ IF rlock[rec] = {} /\ status[rec] \notin {"none", "forgotten"}
                              THEN /\ rlock' = [rlock EXCEPT ![rec] = {self}]
                                   /\ forgetting' = [forgetting EXCEPT ![self] = rec]
                              ELSE /\ TRUE
                                   /\ UNCHANGED << rlock, forgetting >>
                /\ pc' = [pc EXCEPT ![self] = "Forgot"]
                /\ UNCHANGED << status, admitter, turn, orphan, run, spawned, 
                                killed, asked, cutShort, liveSkipped, 
                                crashedLie, endLost, tookAhead, liveAtTake, 
                                found >>

Forgot(self) == /\ pc[self] = "Forgot"
                /\ IF forgetting[self] /= "none"
                      THEN /\ status' = [status EXCEPT ![forgetting[self]] = "forgotten"]
                           /\ rlock' = [rlock EXCEPT ![forgetting[self]] = rlock[forgetting[self]] \ {self}]
                      ELSE /\ TRUE
                           /\ UNCHANGED << status, rlock >>
                /\ pc' = [pc EXCEPT ![self] = "Pipeline"]
                /\ UNCHANGED << admitter, turn, orphan, run, spawned, killed, 
                                asked, cutShort, liveSkipped, crashedLie, 
                                endLost, tookAhead, liveAtTake, forgetting, 
                                found >>

Pipeline(self) == /\ pc[self] = "Pipeline"
                  /\ IF self \in asked
                        THEN /\ status' = [status EXCEPT ![RecW(self)] = "failed"]
                        ELSE /\ \/ /\ status' = [status EXCEPT ![RecW(self)] = "done"]
                                \/ /\ status' = [status EXCEPT ![RecW(self)] = "failed"]
                  /\ pc' = [pc EXCEPT ![self] = "Exit"]
                  /\ UNCHANGED << rlock, admitter, turn, orphan, run, spawned, 
                                  killed, asked, cutShort, liveSkipped, 
                                  crashedLie, endLost, tookAhead, liveAtTake, 
                                  forgetting, found >>

Stopped(self) == /\ pc[self] = "Stopped"
                 /\ status' = [status EXCEPT ![RecW(self)] = "failed"]
                 /\ pc' = [pc EXCEPT ![self] = "Exit"]
                 /\ UNCHANGED << rlock, admitter, turn, orphan, run, spawned, 
                                 killed, asked, cutShort, liveSkipped, 
                                 crashedLie, endLost, tookAhead, liveAtTake, 
                                 forgetting, found >>

Exit(self) == /\ pc[self] = "Exit"
              /\ run' = [run EXCEPT ![self] = "none"]
              /\ turn' = turn \ {self}
              /\ rlock' = [rlock EXCEPT ![RecW(self)] = rlock[RecW(self)] \ {self}]
              /\ pc' = [pc EXCEPT ![self] = "Done"]
              /\ UNCHANGED << status, admitter, orphan, spawned, killed, asked, 
                              cutShort, liveSkipped, crashedLie, endLost, 
                              tookAhead, liveAtTake, forgetting, found >>

worker(self) == Spawned(self) \/ Announce(self) \/ LiveCheck(self)
                   \/ TryTurn(self) \/ Recheck(self) \/ Between(self)
                   \/ Job(self) \/ Forget(self) \/ Forgot(self)
                   \/ Pipeline(self) \/ Stopped(self) \/ Exit(self)

TakeLock == /\ pc[TakeId] = "TakeLock"
            /\ IF TurnFree
                  THEN /\ turn' = {TakeId}
                       /\ pc' = [pc EXCEPT ![TakeId] = "TakeOrphans"]
                  ELSE /\ pc' = [pc EXCEPT ![TakeId] = "Done"]
                       /\ turn' = turn
            /\ UNCHANGED << status, rlock, admitter, orphan, run, spawned, 
                            killed, asked, cutShort, liveSkipped, crashedLie, 
                            endLost, tookAhead, liveAtTake, forgetting, found >>

TakeOrphans == /\ pc[TakeId] = "TakeOrphans"
               /\ IF TRUE
                     THEN /\ orphan' = FALSE
                     ELSE /\ TRUE
                          /\ UNCHANGED orphan
               /\ pc' = [pc EXCEPT ![TakeId] = "TakeAdmit"]
               /\ UNCHANGED << status, rlock, admitter, turn, run, spawned, 
                               killed, asked, cutShort, liveSkipped, 
                               crashedLie, endLost, tookAhead, liveAtTake, 
                               forgetting, found >>

TakeAdmit == /\ pc[TakeId] = "TakeAdmit"
             /\ IF TakeAdmits
                   THEN /\ admitter = {}
                        /\ admitter' = {TakeId}
                   ELSE /\ TRUE
                        /\ UNCHANGED admitter
             /\ pc' = [pc EXCEPT ![TakeId] = "TakeLook"]
             /\ UNCHANGED << status, rlock, turn, orphan, run, spawned, killed, 
                             asked, cutShort, liveSkipped, crashedLie, endLost, 
                             tookAhead, liveAtTake, forgetting, found >>

TakeLook == /\ pc[TakeId] = "TakeLook"
            /\ admitter' = admitter \ {TakeId}
            /\ IF TakeLooks /\ Waiting /= {}
                  THEN /\ turn' = {}
                       /\ pc' = [pc EXCEPT ![TakeId] = "Done"]
                       /\ UNCHANGED tookAhead
                  ELSE /\ IF Waiting /= {} \/ Admitted /= {}
                             THEN /\ tookAhead' = TRUE
                             ELSE /\ TRUE
                                  /\ UNCHANGED tookAhead
                       /\ pc' = [pc EXCEPT ![TakeId] = "TakeEnd"]
                       /\ turn' = turn
            /\ UNCHANGED << status, rlock, orphan, run, spawned, killed, asked, 
                            cutShort, liveSkipped, crashedLie, endLost, 
                            liveAtTake, forgetting, found >>

TakeEnd == /\ pc[TakeId] = "TakeEnd"
           /\ turn' = {}
           /\ pc' = [pc EXCEPT ![TakeId] = "Done"]
           /\ UNCHANGED << status, rlock, admitter, orphan, run, spawned, 
                           killed, asked, cutShort, liveSkipped, crashedLie, 
                           endLost, tookAhead, liveAtTake, forgetting, found >>

take == TakeLock \/ TakeOrphans \/ TakeAdmit \/ TakeLook \/ TakeEnd

Begin == /\ pc[StopId] = "Begin"
         /\ found' = {w \in Workers : Alive(w) /\ Live(RecW(w))}
         /\ pc' = [pc EXCEPT ![StopId] = "Look"]
         /\ UNCHANGED << status, rlock, admitter, turn, orphan, run, spawned, 
                         killed, asked, cutShort, liveSkipped, crashedLie, 
                         endLost, tookAhead, liveAtTake, forgetting >>

Look == /\ pc[StopId] = "Look"
        /\ IF \/ \E w \in Workers : run[w] /= "none" /\ Live(RecW(w))
              \/ StopProbes /\ \E rec \in Records : Live(rec) /\ status[rec] /= "none" /\ rlock[rec] /= {}
              THEN /\ asked' = (asked \cup {w \in Workers : run[w] /= "none" /\ Live(RecW(w))})
                   /\ pc' = [pc EXCEPT ![StopId] = "Look"]
              ELSE /\ pc' = [pc EXCEPT ![StopId] = "End"]
                   /\ asked' = asked
        /\ UNCHANGED << status, rlock, admitter, turn, orphan, run, spawned, 
                        killed, cutShort, liveSkipped, crashedLie, endLost, 
                        tookAhead, liveAtTake, forgetting, found >>

End == /\ pc[StopId] = "End"
       /\ IF TRUE
             THEN /\ orphan' = FALSE
             ELSE /\ TRUE
                  /\ UNCHANGED orphan
       /\ pc' = [pc EXCEPT ![StopId] = "Done"]
       /\ UNCHANGED << status, rlock, admitter, turn, run, spawned, killed, 
                       asked, cutShort, liveSkipped, crashedLie, endLost, 
                       tookAhead, liveAtTake, forgetting, found >>

stopper == Begin \/ Look \/ End

CheckState(self) == /\ pc[self] = "CheckState"
                    /\ IF status["A"] /= "running"
                          THEN /\ pc' = [pc EXCEPT ![self] = "Done"]
                          ELSE /\ pc' = [pc EXCEPT ![self] = "CheckLock"]
                    /\ UNCHANGED << status, rlock, admitter, turn, orphan, run, 
                                    spawned, killed, asked, cutShort, 
                                    liveSkipped, crashedLie, endLost, 
                                    tookAhead, liveAtTake, forgetting, found >>

CheckLock(self) == /\ pc[self] = "CheckLock"
                   /\ IF ~CheckLocks
                         THEN /\ TRUE
                              /\ pc' = [pc EXCEPT ![self] = "Settle"]
                              /\ rlock' = rlock
                         ELSE /\ IF rlock["A"] = {}
                                    THEN /\ rlock' = [rlock EXCEPT !["A"] = {self}]
                                         /\ pc' = [pc EXCEPT ![self] = "Settle"]
                                    ELSE /\ pc' = [pc EXCEPT ![self] = "Done"]
                                         /\ rlock' = rlock
                   /\ UNCHANGED << status, admitter, turn, orphan, run, 
                                   spawned, killed, asked, cutShort, 
                                   liveSkipped, crashedLie, endLost, tookAhead, 
                                   liveAtTake, forgetting, found >>

Settle(self) == /\ pc[self] = "Settle"
                /\ IF status["A"] = "running" \/ ~CheckAgain
                      THEN /\ IF \E w \in Workers : Alive(w) /\ RecW(w) = "A"
                                 THEN /\ crashedLie' = TRUE
                                 ELSE /\ TRUE
                                      /\ UNCHANGED crashedLie
                           /\ IF status["A"] /= "running"
                                 THEN /\ endLost' = TRUE
                                 ELSE /\ TRUE
                                      /\ UNCHANGED endLost
                           /\ status' = [status EXCEPT !["A"] = "failed"]
                      ELSE /\ TRUE
                           /\ UNCHANGED << status, crashedLie, endLost >>
                /\ pc' = [pc EXCEPT ![self] = "Settled"]
                /\ UNCHANGED << rlock, admitter, turn, orphan, run, spawned, 
                                killed, asked, cutShort, liveSkipped, 
                                tookAhead, liveAtTake, forgetting, found >>

Settled(self) == /\ pc[self] = "Settled"
                 /\ rlock' = [rlock EXCEPT !["A"] = rlock["A"] \ {self}]
                 /\ pc' = [pc EXCEPT ![self] = "Done"]
                 /\ UNCHANGED << status, admitter, turn, orphan, run, spawned, 
                                 killed, asked, cutShort, liveSkipped, 
                                 crashedLie, endLost, tookAhead, liveAtTake, 
                                 forgetting, found >>

checker(self) == CheckState(self) \/ CheckLock(self) \/ Settle(self)
                    \/ Settled(self)

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == /\ \A self \in ProcSet: pc[self] = "Done"
               /\ UNCHANGED vars

Next == take \/ stopper
           \/ (\E self \in Req: request(self))
           \/ (\E self \in Workers: worker(self))
           \/ (\E self \in Checks: checker(self))
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(\A self \in ProcSet: pc[self] = "Done")

\* END TRANSLATION

(* SIGKILL, the memory killer, a closed terminal: no finally runs, the kernel drops the flocks. A worker killed while
   its tools run may leave one running. *)
Dies(p) ==
    /\ ~killed
    /\ pc[p] \notin {"Done", "Spawned"}
    /\ killed' = TRUE
    /\ pc' = [pc EXCEPT ![p] = "Done"]
    /\ rlock' = [rec \in Records |-> rlock[rec] \ {p}]
    /\ admitter' = admitter \ {p}
    /\ turn' = turn \ {p}
    /\ run' = IF p \in Workers THEN [run EXCEPT ![p] = "none"] ELSE run
    /\ cutShort' = IF p \in Req /\ pc[p] = "Announced" /\ run[W(p)] = "none" THEN cutShort \cup {p} ELSE cutShort
    /\ \/ orphan' = orphan
       \/ pc[p] = "Pipeline" /\ orphan' = TRUE
    /\ UNCHANGED <<status, spawned, asked, liveSkipped, crashedLie, endLost, tookAhead, liveAtTake, forgetting, found>>

(* The orphan ends by itself, or never: a hung tool. *)
ToolEnds == orphan /\ orphan' = FALSE /\ UNCHANGED <<status, rlock, admitter, turn, run, spawned, killed, asked,
    cutShort, liveSkipped, crashedLie, endLost, tookAhead, pc, liveAtTake, forgetting, found>>

TurnSpec == /\ Init
            /\ [][Next \/ ToolEnds \/ \E p \in Req \cup Workers \cup {TakeId} \cup Checks : Dies(p)]_vars
            /\ \A self \in Req : WF_vars(request(self))
            /\ \A self \in Workers : WF_vars(worker(self))
            /\ WF_vars(take)
            /\ WF_vars(stopper)
            /\ \A self \in Checks : WF_vars(checker(self))

(* One job holds the Mac: a worker, a command that took the turn now, or the tool a killed worker left. *)
OneJob == Cardinality(turn) + (IF orphan THEN 1 ELSE 0) <= 1

(* A live save waiting when a job of another library takes the turn never waits behind that job. *)
LiveGoesFirst == ~liveSkipped

(* A command that takes the turn now keeps it only when no job waits for it or is being admitted. *)
TakeNowLeavesWaitingJobs == ~tookAhead

(* a request or a check marks a record crashed only when its worker is dead. *)
CrashedMeansDead == ~crashedLie

(* A check never writes crashed over the end a worker wrote. *)
EndIsKept == ~endLost

(* Never more than max_waiting jobs wait, but one more for each request killed while its worker starts. *)
WaitingCapped == Cardinality(Waiting) <= Max + Cardinality(cutShort)

(* A job's start forgets another record, never the record of a worker still alive. *)
NeverForgetsAJobsRecord == \A w \in Workers : Alive(w) => status[RecW(w)] /= "forgotten"

(* unreel stop returns only when every worker alive at its start has ended. *)
StopEndsWhatItFound == pc[StopId] = "Done" => \A w \in found : ~Alive(w)

(* Every job that waits for the turn ends: a killed worker's turn and its orphan are freed, no job yields forever. *)
EveryWaitEnds == \A w \in Workers : run[w] = "waiting" ~> pc[w] = "Done"
=============================================================================
