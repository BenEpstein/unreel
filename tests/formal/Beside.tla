------------------------------- MODULE Beside -------------------------------
(***************************************************************************)
(* The screen read beside the words: one job, two threads, two tool slots. *)
(*                                                                         *)
(* A tool here is one Job.run, its exit steps folded into one: the guard   *)
(* spec holds those for each slot. The lifetime peak stays readable until  *)
(* the reap (WNOWAIT), so a shrinking footprint changes no check and is    *)
(* left out.                                                               *)
(***************************************************************************)
EXTENDS Naturals, Sequences, TLC

CONSTANTS
    SuryaWaitsForWords,  \* _ocr waits for words_ended before Surya
    ShutdownWaits,       \* call_off waits for the screen thread (ThreadPoolExecutor.shutdown(wait=True))
    OwnSlot,             \* Job.beside runs the screen in TOOL_SLOTS[1], not the words' slot
    LastSample,          \* Job.run's finally samples the final lifetime peak, after the kill
    KeepGone             \* _Peaks keeps an ended tool's peak until the tool beside it samples or ends

Slots == {0, 1}
MaxFootprint == 2
\* One tool alone stays under the limit; two at their most pass it.
Limit == 2 * MaxFootprint - 1
Other(s) == 1 - s
Max(a, b) == IF a > b THEN a ELSE b
ScreenSlot == IF OwnSlot THEN 1 ELSE 0
Threads == {"words", "screen"}

(* --algorithm Beside
variables
    tool = [s \in Slots |-> "none"],
    kind = [s \in Slots |-> "none"],
    footprint = [s \in Slots |-> 0],
    life = [s \in Slots |-> 0],         \* its lifetime peak, ri_lifetime_max_phys_footprint
    stored = [s \in Slots |-> 0],       \* _Peaks.live, 0 for a slot it does not hold
    gone = [s \in Slots |-> 0],         \* _Peaks.gone, 0 for a slot it does not hold
    started = FALSE,                    \* language_known started the screen thread
    calledOff = FALSE,                  \* Beside._called_off
    wordsEnded = FALSE,                 \* Beside._words_ended
    stopAsked = FALSE,                  \* unreel stop: _STOP_ASKED
    failed = [p \in Threads |-> FALSE],
    memoryFailed = FALSE,
    overLimitTogether = FALSE,
    spawnedOnLiveSlot = FALSE;

define
    Live(s) == tool[s] /= "none"
    \* Job.check: stop for both, called off for Job.beside's own event only
    Halted(p) == stopAsked \/ (p = "screen" /\ calledOff)
end define;

\* guard.Job.run
procedure Run(slot = 0, what = "none")
variables exited = FALSE, measured = 0;
begin
Spawn:      \* self.peaks.running(self.slot), then subprocess.Popen in the slot; .child of the slot
    if Live(slot) then spawnedOnLiveSlot := TRUE; end if;
    tool[slot] := "running";
    kind[slot] := what;
    footprint[slot] := 0;
    life[slot] := 0;
Check:      \* self.check()
    if Halted(self) then
        failed[self] := TRUE;
        goto Finally;
    end if;
Watch:      \* whisper's watch, named_and_hebrew: a language named calls language_known
    if what = "whisper" then
        either started := TRUE; or skip; end either;
    end if;
Sample:     \* waitid WNOHANG|WNOWAIT, the peak, self.peaks.together(self.slot, peak)
    exited := tool[slot] = "exited";
    with beside = Max(stored[Other(slot)], gone[Other(slot)]) do
        stored[slot] := life[slot];
        gone[Other(slot)] := 0;
        measured := Max(measured, life[slot] + beside);
    end with;
Decide:     \* if exited or over the limit: break; else the kqueue wait, a sample at most
    if ~exited /\ measured <= Limit then goto Check; end if;
Finally:    \* the last sample's read, summed_peaks(recorded), then _kill_group(proc.pid), microseconds apart
    if tool[slot] = "running" then
        tool[slot] := "exited";
        footprint[slot] := 0;
    end if;
Last:       \* the last sample's sum, self.peaks.together(self.slot, peak)
    if LastSample then
        with beside = Max(stored[Other(slot)], gone[Other(slot)]) do
            stored[slot] := life[slot];
            gone[Other(slot)] := 0;
            measured := Max(measured, life[slot] + beside);
        end with;
    end if;
Over:       \* os.wait4; measured against the limit
    if measured > Limit then
        memoryFailed := TRUE;
        failed[self] := TRUE;
    end if;
Reap:       \* self.peaks.running's exit
    gone := [s \in Slots |->
        IF s /= slot THEN 0
        ELSE IF KeepGone /\ Live(Other(slot)) THEN Max(stored[slot], gone[slot])
        ELSE gone[slot]];
    tool[slot] := "none";
    kind[slot] := "none";
    stored[slot] := 0;
    return;
end procedure;

\* job._pipeline
process words = "words"
variables chunk = 0;
begin
Fetch:      \* fetch.info and _captions_or_media download the media
    call Run(0, "ytdlp");
Fetched:
    if failed["words"] then goto CallOff; end if;
Chunk:      \* words.transcribe: a chunk calls language_known first when the language is already known. A post's
            \* videos, heard one after another, pass none: no screen starts beside them
    either started := TRUE; or skip; end either;
    call Run(0, "whisper");
Heard:
    if failed["words"] then
        goto CallOff;
    else
        chunk := chunk + 1;
        if chunk < 2 then goto Chunk; end if;
    end if;
Stage:      \* screen.stage: a screen kept from before, or Hebrew off, raises or returns before take
    either goto CallOff; or skip; end either;
Take:       \* Beside.take(hebrew_speech)
    if ~started then
        goto Alone;
    else
        either
            wordsEnded := TRUE;
            goto Result;
        or
            calledOff := TRUE;
        end either;
    end if;
TakeEnded:  \* the speech is Hebrew: call_off sets called_off, then words_ended
    wordsEnded := TRUE;
TakeShutdown:   \* self._pool.shutdown()
    if ShutdownWaits then await pc["screen"] = "Done"; end if;
Alone:      \* screen._read_source(job, ...) in slot 0, the screen read alone
    call Run(0, "vision");
    goto CallOff;
Result:     \* self._read.result(): the screen thread's failure is the job's
    await pc["screen"] = "Done";
CallOff:    \* finally: beside.call_off(), called_off first
    calledOff := TRUE;
WordsEnded:
    wordsEnded := TRUE;
Shutdown:
    if ShutdownWaits /\ started then await pc["screen"] = "Done"; end if;
end process;

\* screen._read_source on Job.beside
process screen = "screen"
variables batch = 0;
begin
Idle:       \* the thread exists once language_known starts it
    await started \/ pc["words"] = "Done";
    if ~started then goto End; end if;
Download:   \* fetch.video, yt-dlp
    call Run(ScreenSlot, "ytdlp");
Downloaded:
    if failed["screen"] then goto End; end if;
Vision:     \* _vision: VISION_FRAMES_BESIDE frames a run
    call Run(ScreenSlot, "vision");
Read:
    if failed["screen"] then
        goto End;
    else
        batch := batch + 1;
        if batch < 2 then goto Vision; end if;
    end if;
Ocrs:       \* a screen model only when the screen shows Hebrew or screen_model names one
    either goto Pick; or skip; end either;
WordsWait:  \* words_ended.wait(), then job.check()
    if SuryaWaitsForWords then await wordsEnded; end if;
    if Halted("screen") then failed["screen"] := TRUE; goto End; end if;
Surya:      \* surya_blocks, or _marked_blocks: Hebrew's marked frames, then the rest, folded into one run
    call Run(ScreenSlot, "surya");
Fallback:   \* no Hebrew in the marks: the English screen model reads, when screen_model names a Surya model
    if failed["screen"] then
        goto End;
    else
        either goto End; or call Run(ScreenSlot, "surya"); goto End; end either;
    end if;
Pick:       \* Vision alone: _read's words_ended.wait() and job.check() before the pictures are picked by the speech
    await wordsEnded;
    if Halted("screen") then failed["screen"] := TRUE; end if;
End:
    skip;
end process;

process kernel = "kernel"
begin
Kernel:
    while pc["words"] /= "Done" \/ pc["screen"] /= "Done" do
        either
            with s \in {t \in Slots : tool[t] = "running" /\ footprint[t] < MaxFootprint} do
                footprint[s] := footprint[s] + 1;
                if footprint[s] > life[s] then life[s] := footprint[s]; end if;
                if footprint[s] + footprint[Other(s)] > Limit then overLimitTogether := TRUE; end if;
            end with;
        or
            with s \in {t \in Slots : tool[t] = "running"} do
                tool[s] := "exited";
                footprint[s] := 0;
            end with;
        end either;
    end while;
end process;
end algorithm; *)
\* BEGIN TRANSLATION
VARIABLES tool, kind, footprint, life, stored, gone, started, calledOff, 
          wordsEnded, stopAsked, failed, memoryFailed, overLimitTogether, 
          spawnedOnLiveSlot, pc, stack

(* define statement *)
Live(s) == tool[s] /= "none"

Halted(p) == stopAsked \/ (p = "screen" /\ calledOff)

VARIABLES slot, what, exited, measured, chunk, batch

vars == << tool, kind, footprint, life, stored, gone, started, calledOff, 
           wordsEnded, stopAsked, failed, memoryFailed, overLimitTogether, 
           spawnedOnLiveSlot, pc, stack, slot, what, exited, measured, chunk, 
           batch >>

ProcSet == {"words"} \cup {"screen"} \cup {"kernel"}

Init == (* Global variables *)
        /\ tool = [s \in Slots |-> "none"]
        /\ kind = [s \in Slots |-> "none"]
        /\ footprint = [s \in Slots |-> 0]
        /\ life = [s \in Slots |-> 0]
        /\ stored = [s \in Slots |-> 0]
        /\ gone = [s \in Slots |-> 0]
        /\ started = FALSE
        /\ calledOff = FALSE
        /\ wordsEnded = FALSE
        /\ stopAsked = FALSE
        /\ failed = [p \in Threads |-> FALSE]
        /\ memoryFailed = FALSE
        /\ overLimitTogether = FALSE
        /\ spawnedOnLiveSlot = FALSE
        (* Procedure Run *)
        /\ slot = [ self \in ProcSet |-> 0]
        /\ what = [ self \in ProcSet |-> "none"]
        /\ exited = [ self \in ProcSet |-> FALSE]
        /\ measured = [ self \in ProcSet |-> 0]
        (* Process words *)
        /\ chunk = 0
        (* Process screen *)
        /\ batch = 0
        /\ stack = [self \in ProcSet |-> << >>]
        /\ pc = [self \in ProcSet |-> CASE self = "words" -> "Fetch"
                                        [] self = "screen" -> "Idle"
                                        [] self = "kernel" -> "Kernel"]

Spawn(self) == /\ pc[self] = "Spawn"
               /\ IF Live(slot[self])
                     THEN /\ spawnedOnLiveSlot' = TRUE
                     ELSE /\ TRUE
                          /\ UNCHANGED spawnedOnLiveSlot
               /\ tool' = [tool EXCEPT ![slot[self]] = "running"]
               /\ kind' = [kind EXCEPT ![slot[self]] = what[self]]
               /\ footprint' = [footprint EXCEPT ![slot[self]] = 0]
               /\ life' = [life EXCEPT ![slot[self]] = 0]
               /\ pc' = [pc EXCEPT ![self] = "Check"]
               /\ UNCHANGED << stored, gone, started, calledOff, wordsEnded, 
                               stopAsked, failed, memoryFailed, 
                               overLimitTogether, stack, slot, what, exited, 
                               measured, chunk, batch >>

Check(self) == /\ pc[self] = "Check"
               /\ IF Halted(self)
                     THEN /\ failed' = [failed EXCEPT ![self] = TRUE]
                          /\ pc' = [pc EXCEPT ![self] = "Finally"]
                     ELSE /\ pc' = [pc EXCEPT ![self] = "Watch"]
                          /\ UNCHANGED failed
               /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                               started, calledOff, wordsEnded, stopAsked, 
                               memoryFailed, overLimitTogether, 
                               spawnedOnLiveSlot, stack, slot, what, exited, 
                               measured, chunk, batch >>

Watch(self) == /\ pc[self] = "Watch"
               /\ IF what[self] = "whisper"
                     THEN /\ \/ /\ started' = TRUE
                             \/ /\ TRUE
                                /\ UNCHANGED started
                     ELSE /\ TRUE
                          /\ UNCHANGED started
               /\ pc' = [pc EXCEPT ![self] = "Sample"]
               /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                               calledOff, wordsEnded, stopAsked, failed, 
                               memoryFailed, overLimitTogether, 
                               spawnedOnLiveSlot, stack, slot, what, exited, 
                               measured, chunk, batch >>

Sample(self) == /\ pc[self] = "Sample"
                /\ exited' = [exited EXCEPT ![self] = tool[slot[self]] = "exited"]
                /\ LET beside == Max(stored[Other(slot[self])], gone[Other(slot[self])]) IN
                     /\ stored' = [stored EXCEPT ![slot[self]] = life[slot[self]]]
                     /\ gone' = [gone EXCEPT ![Other(slot[self])] = 0]
                     /\ measured' = [measured EXCEPT ![self] = Max(measured[self], life[slot[self]] + beside)]
                /\ pc' = [pc EXCEPT ![self] = "Decide"]
                /\ UNCHANGED << tool, kind, footprint, life, started, 
                                calledOff, wordsEnded, stopAsked, failed, 
                                memoryFailed, overLimitTogether, 
                                spawnedOnLiveSlot, stack, slot, what, chunk, 
                                batch >>

Decide(self) == /\ pc[self] = "Decide"
                /\ IF ~exited[self] /\ measured[self] <= Limit
                      THEN /\ pc' = [pc EXCEPT ![self] = "Check"]
                      ELSE /\ pc' = [pc EXCEPT ![self] = "Finally"]
                /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                                started, calledOff, wordsEnded, stopAsked, 
                                failed, memoryFailed, overLimitTogether, 
                                spawnedOnLiveSlot, stack, slot, what, exited, 
                                measured, chunk, batch >>

Finally(self) == /\ pc[self] = "Finally"
                 /\ IF tool[slot[self]] = "running"
                       THEN /\ tool' = [tool EXCEPT ![slot[self]] = "exited"]
                            /\ footprint' = [footprint EXCEPT ![slot[self]] = 0]
                       ELSE /\ TRUE
                            /\ UNCHANGED << tool, footprint >>
                 /\ pc' = [pc EXCEPT ![self] = "Last"]
                 /\ UNCHANGED << kind, life, stored, gone, started, calledOff, 
                                 wordsEnded, stopAsked, failed, memoryFailed, 
                                 overLimitTogether, spawnedOnLiveSlot, stack, 
                                 slot, what, exited, measured, chunk, batch >>

Last(self) == /\ pc[self] = "Last"
              /\ IF LastSample
                    THEN /\ LET beside == Max(stored[Other(slot[self])], gone[Other(slot[self])]) IN
                              /\ stored' = [stored EXCEPT ![slot[self]] = life[slot[self]]]
                              /\ gone' = [gone EXCEPT ![Other(slot[self])] = 0]
                              /\ measured' = [measured EXCEPT ![self] = Max(measured[self], life[slot[self]] + beside)]
                    ELSE /\ TRUE
                         /\ UNCHANGED << stored, gone, measured >>
              /\ pc' = [pc EXCEPT ![self] = "Over"]
              /\ UNCHANGED << tool, kind, footprint, life, started, calledOff, 
                              wordsEnded, stopAsked, failed, memoryFailed, 
                              overLimitTogether, spawnedOnLiveSlot, stack, 
                              slot, what, exited, chunk, batch >>

Over(self) == /\ pc[self] = "Over"
              /\ IF measured[self] > Limit
                    THEN /\ memoryFailed' = TRUE
                         /\ failed' = [failed EXCEPT ![self] = TRUE]
                    ELSE /\ TRUE
                         /\ UNCHANGED << failed, memoryFailed >>
              /\ pc' = [pc EXCEPT ![self] = "Reap"]
              /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                              started, calledOff, wordsEnded, stopAsked, 
                              overLimitTogether, spawnedOnLiveSlot, stack, 
                              slot, what, exited, measured, chunk, batch >>

Reap(self) == /\ pc[self] = "Reap"
              /\ gone' =     [s \in Slots |->
                         IF s /= slot[self] THEN 0
                         ELSE IF KeepGone /\ Live(Other(slot[self])) THEN Max(stored[slot[self]], gone[slot[self]])
                         ELSE gone[slot[self]]]
              /\ tool' = [tool EXCEPT ![slot[self]] = "none"]
              /\ kind' = [kind EXCEPT ![slot[self]] = "none"]
              /\ stored' = [stored EXCEPT ![slot[self]] = 0]
              /\ pc' = [pc EXCEPT ![self] = Head(stack[self]).pc]
              /\ exited' = [exited EXCEPT ![self] = Head(stack[self]).exited]
              /\ measured' = [measured EXCEPT ![self] = Head(stack[self]).measured]
              /\ slot' = [slot EXCEPT ![self] = Head(stack[self]).slot]
              /\ what' = [what EXCEPT ![self] = Head(stack[self]).what]
              /\ stack' = [stack EXCEPT ![self] = Tail(stack[self])]
              /\ UNCHANGED << footprint, life, started, calledOff, wordsEnded, 
                              stopAsked, failed, memoryFailed, 
                              overLimitTogether, spawnedOnLiveSlot, chunk, 
                              batch >>

Run(self) == Spawn(self) \/ Check(self) \/ Watch(self) \/ Sample(self)
                \/ Decide(self) \/ Finally(self) \/ Last(self)
                \/ Over(self) \/ Reap(self)

Fetch == /\ pc["words"] = "Fetch"
         /\ /\ slot' = [slot EXCEPT !["words"] = 0]
            /\ stack' = [stack EXCEPT !["words"] = << [ procedure |->  "Run",
                                                        pc        |->  "Fetched",
                                                        exited    |->  exited["words"],
                                                        measured  |->  measured["words"],
                                                        slot      |->  slot["words"],
                                                        what      |->  what["words"] ] >>
                                                    \o stack["words"]]
            /\ what' = [what EXCEPT !["words"] = "ytdlp"]
         /\ exited' = [exited EXCEPT !["words"] = FALSE]
         /\ measured' = [measured EXCEPT !["words"] = 0]
         /\ pc' = [pc EXCEPT !["words"] = "Spawn"]
         /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                         calledOff, wordsEnded, stopAsked, failed, 
                         memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                         chunk, batch >>

Fetched == /\ pc["words"] = "Fetched"
           /\ IF failed["words"]
                 THEN /\ pc' = [pc EXCEPT !["words"] = "CallOff"]
                 ELSE /\ pc' = [pc EXCEPT !["words"] = "Chunk"]
           /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                           calledOff, wordsEnded, stopAsked, failed, 
                           memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                           stack, slot, what, exited, measured, chunk, batch >>

Chunk == /\ pc["words"] = "Chunk"
         /\ \/ /\ started' = TRUE
            \/ /\ TRUE
               /\ UNCHANGED started
         /\ /\ slot' = [slot EXCEPT !["words"] = 0]
            /\ stack' = [stack EXCEPT !["words"] = << [ procedure |->  "Run",
                                                        pc        |->  "Heard",
                                                        exited    |->  exited["words"],
                                                        measured  |->  measured["words"],
                                                        slot      |->  slot["words"],
                                                        what      |->  what["words"] ] >>
                                                    \o stack["words"]]
            /\ what' = [what EXCEPT !["words"] = "whisper"]
         /\ exited' = [exited EXCEPT !["words"] = FALSE]
         /\ measured' = [measured EXCEPT !["words"] = 0]
         /\ pc' = [pc EXCEPT !["words"] = "Spawn"]
         /\ UNCHANGED << tool, kind, footprint, life, stored, gone, calledOff, 
                         wordsEnded, stopAsked, failed, memoryFailed, 
                         overLimitTogether, spawnedOnLiveSlot, chunk, batch >>

Heard == /\ pc["words"] = "Heard"
         /\ IF failed["words"]
               THEN /\ pc' = [pc EXCEPT !["words"] = "CallOff"]
                    /\ chunk' = chunk
               ELSE /\ chunk' = chunk + 1
                    /\ IF chunk' < 2
                          THEN /\ pc' = [pc EXCEPT !["words"] = "Chunk"]
                          ELSE /\ pc' = [pc EXCEPT !["words"] = "Stage"]
         /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                         calledOff, wordsEnded, stopAsked, failed, 
                         memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                         stack, slot, what, exited, measured, batch >>

Stage == /\ pc["words"] = "Stage"
         /\ \/ /\ pc' = [pc EXCEPT !["words"] = "CallOff"]
            \/ /\ TRUE
               /\ pc' = [pc EXCEPT !["words"] = "Take"]
         /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                         calledOff, wordsEnded, stopAsked, failed, 
                         memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                         stack, slot, what, exited, measured, chunk, batch >>

Take == /\ pc["words"] = "Take"
        /\ IF ~started
              THEN /\ pc' = [pc EXCEPT !["words"] = "Alone"]
                   /\ UNCHANGED << calledOff, wordsEnded >>
              ELSE /\ \/ /\ wordsEnded' = TRUE
                         /\ pc' = [pc EXCEPT !["words"] = "Result"]
                         /\ UNCHANGED calledOff
                      \/ /\ calledOff' = TRUE
                         /\ pc' = [pc EXCEPT !["words"] = "TakeEnded"]
                         /\ UNCHANGED wordsEnded
        /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                        stopAsked, failed, memoryFailed, overLimitTogether, 
                        spawnedOnLiveSlot, stack, slot, what, exited, measured, 
                        chunk, batch >>

TakeEnded == /\ pc["words"] = "TakeEnded"
             /\ wordsEnded' = TRUE
             /\ pc' = [pc EXCEPT !["words"] = "TakeShutdown"]
             /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                             started, calledOff, stopAsked, failed, 
                             memoryFailed, overLimitTogether, 
                             spawnedOnLiveSlot, stack, slot, what, exited, 
                             measured, chunk, batch >>

TakeShutdown == /\ pc["words"] = "TakeShutdown"
                /\ IF ShutdownWaits
                      THEN /\ pc["screen"] = "Done"
                      ELSE /\ TRUE
                /\ pc' = [pc EXCEPT !["words"] = "Alone"]
                /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                                started, calledOff, wordsEnded, stopAsked, 
                                failed, memoryFailed, overLimitTogether, 
                                spawnedOnLiveSlot, stack, slot, what, exited, 
                                measured, chunk, batch >>

Alone == /\ pc["words"] = "Alone"
         /\ /\ slot' = [slot EXCEPT !["words"] = 0]
            /\ stack' = [stack EXCEPT !["words"] = << [ procedure |->  "Run",
                                                        pc        |->  "CallOff",
                                                        exited    |->  exited["words"],
                                                        measured  |->  measured["words"],
                                                        slot      |->  slot["words"],
                                                        what      |->  what["words"] ] >>
                                                    \o stack["words"]]
            /\ what' = [what EXCEPT !["words"] = "vision"]
         /\ exited' = [exited EXCEPT !["words"] = FALSE]
         /\ measured' = [measured EXCEPT !["words"] = 0]
         /\ pc' = [pc EXCEPT !["words"] = "Spawn"]
         /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                         calledOff, wordsEnded, stopAsked, failed, 
                         memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                         chunk, batch >>

Result == /\ pc["words"] = "Result"
          /\ pc["screen"] = "Done"
          /\ pc' = [pc EXCEPT !["words"] = "CallOff"]
          /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                          calledOff, wordsEnded, stopAsked, failed, 
                          memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                          stack, slot, what, exited, measured, chunk, batch >>

CallOff == /\ pc["words"] = "CallOff"
           /\ calledOff' = TRUE
           /\ pc' = [pc EXCEPT !["words"] = "WordsEnded"]
           /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                           wordsEnded, stopAsked, failed, memoryFailed, 
                           overLimitTogether, spawnedOnLiveSlot, stack, slot, 
                           what, exited, measured, chunk, batch >>

WordsEnded == /\ pc["words"] = "WordsEnded"
              /\ wordsEnded' = TRUE
              /\ pc' = [pc EXCEPT !["words"] = "Shutdown"]
              /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                              started, calledOff, stopAsked, failed, 
                              memoryFailed, overLimitTogether, 
                              spawnedOnLiveSlot, stack, slot, what, exited, 
                              measured, chunk, batch >>

Shutdown == /\ pc["words"] = "Shutdown"
            /\ IF ShutdownWaits /\ started
                  THEN /\ pc["screen"] = "Done"
                  ELSE /\ TRUE
            /\ pc' = [pc EXCEPT !["words"] = "Done"]
            /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                            calledOff, wordsEnded, stopAsked, failed, 
                            memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                            stack, slot, what, exited, measured, chunk, batch >>

words == Fetch \/ Fetched \/ Chunk \/ Heard \/ Stage \/ Take \/ TakeEnded
            \/ TakeShutdown \/ Alone \/ Result \/ CallOff \/ WordsEnded
            \/ Shutdown

Idle == /\ pc["screen"] = "Idle"
        /\ started \/ pc["words"] = "Done"
        /\ IF ~started
              THEN /\ pc' = [pc EXCEPT !["screen"] = "End"]
              ELSE /\ pc' = [pc EXCEPT !["screen"] = "Download"]
        /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                        calledOff, wordsEnded, stopAsked, failed, memoryFailed, 
                        overLimitTogether, spawnedOnLiveSlot, stack, slot, 
                        what, exited, measured, chunk, batch >>

Download == /\ pc["screen"] = "Download"
            /\ /\ slot' = [slot EXCEPT !["screen"] = ScreenSlot]
               /\ stack' = [stack EXCEPT !["screen"] = << [ procedure |->  "Run",
                                                            pc        |->  "Downloaded",
                                                            exited    |->  exited["screen"],
                                                            measured  |->  measured["screen"],
                                                            slot      |->  slot["screen"],
                                                            what      |->  what["screen"] ] >>
                                                        \o stack["screen"]]
               /\ what' = [what EXCEPT !["screen"] = "ytdlp"]
            /\ exited' = [exited EXCEPT !["screen"] = FALSE]
            /\ measured' = [measured EXCEPT !["screen"] = 0]
            /\ pc' = [pc EXCEPT !["screen"] = "Spawn"]
            /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                            calledOff, wordsEnded, stopAsked, failed, 
                            memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                            chunk, batch >>

Downloaded == /\ pc["screen"] = "Downloaded"
              /\ IF failed["screen"]
                    THEN /\ pc' = [pc EXCEPT !["screen"] = "End"]
                    ELSE /\ pc' = [pc EXCEPT !["screen"] = "Vision"]
              /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                              started, calledOff, wordsEnded, stopAsked, 
                              failed, memoryFailed, overLimitTogether, 
                              spawnedOnLiveSlot, stack, slot, what, exited, 
                              measured, chunk, batch >>

Vision == /\ pc["screen"] = "Vision"
          /\ /\ slot' = [slot EXCEPT !["screen"] = ScreenSlot]
             /\ stack' = [stack EXCEPT !["screen"] = << [ procedure |->  "Run",
                                                          pc        |->  "Read",
                                                          exited    |->  exited["screen"],
                                                          measured  |->  measured["screen"],
                                                          slot      |->  slot["screen"],
                                                          what      |->  what["screen"] ] >>
                                                      \o stack["screen"]]
             /\ what' = [what EXCEPT !["screen"] = "vision"]
          /\ exited' = [exited EXCEPT !["screen"] = FALSE]
          /\ measured' = [measured EXCEPT !["screen"] = 0]
          /\ pc' = [pc EXCEPT !["screen"] = "Spawn"]
          /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                          calledOff, wordsEnded, stopAsked, failed, 
                          memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                          chunk, batch >>

Read == /\ pc["screen"] = "Read"
        /\ IF failed["screen"]
              THEN /\ pc' = [pc EXCEPT !["screen"] = "End"]
                   /\ batch' = batch
              ELSE /\ batch' = batch + 1
                   /\ IF batch' < 2
                         THEN /\ pc' = [pc EXCEPT !["screen"] = "Vision"]
                         ELSE /\ pc' = [pc EXCEPT !["screen"] = "Ocrs"]
        /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                        calledOff, wordsEnded, stopAsked, failed, memoryFailed, 
                        overLimitTogether, spawnedOnLiveSlot, stack, slot, 
                        what, exited, measured, chunk >>

Ocrs == /\ pc["screen"] = "Ocrs"
        /\ \/ /\ pc' = [pc EXCEPT !["screen"] = "Pick"]
           \/ /\ TRUE
              /\ pc' = [pc EXCEPT !["screen"] = "WordsWait"]
        /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                        calledOff, wordsEnded, stopAsked, failed, memoryFailed, 
                        overLimitTogether, spawnedOnLiveSlot, stack, slot, 
                        what, exited, measured, chunk, batch >>

WordsWait == /\ pc["screen"] = "WordsWait"
             /\ IF SuryaWaitsForWords
                   THEN /\ wordsEnded
                   ELSE /\ TRUE
             /\ IF Halted("screen")
                   THEN /\ failed' = [failed EXCEPT !["screen"] = TRUE]
                        /\ pc' = [pc EXCEPT !["screen"] = "End"]
                   ELSE /\ pc' = [pc EXCEPT !["screen"] = "Surya"]
                        /\ UNCHANGED failed
             /\ UNCHANGED << tool, kind, footprint, life, stored, gone, 
                             started, calledOff, wordsEnded, stopAsked, 
                             memoryFailed, overLimitTogether, 
                             spawnedOnLiveSlot, stack, slot, what, exited, 
                             measured, chunk, batch >>

Surya == /\ pc["screen"] = "Surya"
         /\ /\ slot' = [slot EXCEPT !["screen"] = ScreenSlot]
            /\ stack' = [stack EXCEPT !["screen"] = << [ procedure |->  "Run",
                                                         pc        |->  "Fallback",
                                                         exited    |->  exited["screen"],
                                                         measured  |->  measured["screen"],
                                                         slot      |->  slot["screen"],
                                                         what      |->  what["screen"] ] >>
                                                     \o stack["screen"]]
            /\ what' = [what EXCEPT !["screen"] = "surya"]
         /\ exited' = [exited EXCEPT !["screen"] = FALSE]
         /\ measured' = [measured EXCEPT !["screen"] = 0]
         /\ pc' = [pc EXCEPT !["screen"] = "Spawn"]
         /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                         calledOff, wordsEnded, stopAsked, failed, 
                         memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                         chunk, batch >>

Fallback == /\ pc["screen"] = "Fallback"
            /\ IF failed["screen"]
                  THEN /\ pc' = [pc EXCEPT !["screen"] = "End"]
                       /\ UNCHANGED << stack, slot, what, exited, measured >>
                  ELSE /\ \/ /\ pc' = [pc EXCEPT !["screen"] = "End"]
                             /\ UNCHANGED <<stack, slot, what, exited, measured>>
                          \/ /\ /\ slot' = [slot EXCEPT !["screen"] = ScreenSlot]
                                /\ stack' = [stack EXCEPT !["screen"] = << [ procedure |->  "Run",
                                                                             pc        |->  "End",
                                                                             exited    |->  exited["screen"],
                                                                             measured  |->  measured["screen"],
                                                                             slot      |->  slot["screen"],
                                                                             what      |->  what["screen"] ] >>
                                                                         \o stack["screen"]]
                                /\ what' = [what EXCEPT !["screen"] = "surya"]
                             /\ exited' = [exited EXCEPT !["screen"] = FALSE]
                             /\ measured' = [measured EXCEPT !["screen"] = 0]
                             /\ pc' = [pc EXCEPT !["screen"] = "Spawn"]
            /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                            calledOff, wordsEnded, stopAsked, failed, 
                            memoryFailed, overLimitTogether, spawnedOnLiveSlot, 
                            chunk, batch >>

Pick == /\ pc["screen"] = "Pick"
        /\ wordsEnded
        /\ IF Halted("screen")
              THEN /\ failed' = [failed EXCEPT !["screen"] = TRUE]
              ELSE /\ TRUE
                   /\ UNCHANGED failed
        /\ pc' = [pc EXCEPT !["screen"] = "End"]
        /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                        calledOff, wordsEnded, stopAsked, memoryFailed, 
                        overLimitTogether, spawnedOnLiveSlot, stack, slot, 
                        what, exited, measured, chunk, batch >>

End == /\ pc["screen"] = "End"
       /\ TRUE
       /\ pc' = [pc EXCEPT !["screen"] = "Done"]
       /\ UNCHANGED << tool, kind, footprint, life, stored, gone, started, 
                       calledOff, wordsEnded, stopAsked, failed, memoryFailed, 
                       overLimitTogether, spawnedOnLiveSlot, stack, slot, what, 
                       exited, measured, chunk, batch >>

screen == Idle \/ Download \/ Downloaded \/ Vision \/ Read \/ Ocrs
             \/ WordsWait \/ Surya \/ Fallback \/ Pick \/ End

Kernel == /\ pc["kernel"] = "Kernel"
          /\ IF pc["words"] /= "Done" \/ pc["screen"] /= "Done"
                THEN /\ \/ /\ \E s \in {t \in Slots : tool[t] = "running" /\ footprint[t] < MaxFootprint}:
                                /\ footprint' = [footprint EXCEPT ![s] = footprint[s] + 1]
                                /\ IF footprint'[s] > life[s]
                                      THEN /\ life' = [life EXCEPT ![s] = footprint'[s]]
                                      ELSE /\ TRUE
                                           /\ life' = life
                                /\ IF footprint'[s] + footprint'[Other(s)] > Limit
                                      THEN /\ overLimitTogether' = TRUE
                                      ELSE /\ TRUE
                                           /\ UNCHANGED overLimitTogether
                           /\ tool' = tool
                        \/ /\ \E s \in {t \in Slots : tool[t] = "running"}:
                                /\ tool' = [tool EXCEPT ![s] = "exited"]
                                /\ footprint' = [footprint EXCEPT ![s] = 0]
                           /\ UNCHANGED <<life, overLimitTogether>>
                     /\ pc' = [pc EXCEPT !["kernel"] = "Kernel"]
                ELSE /\ pc' = [pc EXCEPT !["kernel"] = "Done"]
                     /\ UNCHANGED << tool, footprint, life, overLimitTogether >>
          /\ UNCHANGED << kind, stored, gone, started, calledOff, wordsEnded, 
                          stopAsked, failed, memoryFailed, spawnedOnLiveSlot, 
                          stack, slot, what, exited, measured, chunk, batch >>

kernel == Kernel

(* Allow infinite stuttering to prevent deadlock on termination. *)
Terminating == /\ \A self \in ProcSet: pc[self] = "Done"
               /\ UNCHANGED vars

Next == words \/ screen \/ kernel
           \/ (\E self \in ProcSet: Run(self))
           \/ Terminating

Spec == Init /\ [][Next]_vars

Termination == <>(\A self \in ProcSet: pc[self] = "Done")

\* END TRANSLATION

\* unreel stop: SIGTERM sets _STOP_ASKED, at any step.
Stop ==
    /\ ~stopAsked
    /\ stopAsked' = TRUE
    /\ UNCHANGED <<tool, kind, footprint, life, stored, gone, started, calledOff, wordsEnded, failed, memoryFailed,
                   overLimitTogether, spawnedOnLiveSlot, pc, stack, slot, what, exited, measured, chunk, batch>>

BesideSpec == Init /\ [][Next \/ Stop]_vars

TypeOK ==
    /\ tool \in [Slots -> {"none", "running", "exited"}]
    /\ kind \in [Slots -> {"none", "ytdlp", "whisper", "vision", "surya"}]
    /\ footprint \in [Slots -> 0..MaxFootprint]
    /\ life \in [Slots -> 0..MaxFootprint]
    /\ stored \in [Slots -> 0..MaxFootprint]
    /\ gone \in [Slots -> 0..MaxFootprint]
    /\ measured \in [ProcSet -> 0..2 * MaxFootprint]
    /\ failed \in [Threads -> BOOLEAN]
    /\ {started, calledOff, wordsEnded, stopAsked, memoryFailed, overLimitTogether, spawnedOnLiveSlot} \subseteq BOOLEAN

(* A slot holds one tool: a run never starts where another is still there. *)
OneToolASlot == ~spawnedOnLiveSlot

(* Two tools at once only for the screen beside the words: its download or Vision beside Whisper. *)
OnlyScreenBesideWords ==
    (Live(0) /\ Live(1)) => kind[0] = "whisper" /\ kind[1] \in {"ytdlp", "vision"}

(* When the job leaves its words and screen, nothing of the screen thread is left: no tool, no stored peak. *)
ScreenEndsWithWords ==
    pc["words"] = "Done" => (started => pc["screen"] = "Done") /\ ~Live(1) /\ stored[1] = 0 /\ gone[1] = 0

(* Two tools whose footprints passed the limit together end in a memory failure, also on a stop. *)
OverlapCaught ==
    (pc["words"] = "Done" /\ overLimitTogether) => memoryFailed
=============================================================================
