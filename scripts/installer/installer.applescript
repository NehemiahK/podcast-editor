-- The setup window your dad sees.
--
-- Everything here exists to avoid showing him a terminal. install.sh does
-- the actual work and is still the thing to run if you have a shell; this
-- watches it and draws a progress bar.
--
-- AppleScript rather than anything nicer because of *when* this runs:
-- before Python, before pip, before any package exists. An applet's
-- `progress` properties give a real native progress window with nothing
-- installed at all, which nothing else here can claim.
--
-- Built by scripts/make_installer_app.py. Edit this file, not the .app.

on run
	-- `path to me` is the applet; install.sh has to be beside it.
	set appletPosix to POSIX path of (path to me)
	set folderPath to do shell script "dirname " & quoted form of appletPosix
	set installerPath to folderPath & "/install.sh"

	if not fileExists(installerPath) then
		display alert "Something is missing" message "This needs to stay in the same folder as the rest of the download. Put it back next to the other files and open it again." as critical buttons {"OK"} default button 1
		return
	end if

	-- A fresh file per run. A stale one from an earlier attempt would send
	-- the bar straight to the end and then hang there.
	set progressFile to do shell script "mktemp /tmp/podcast-editor-setup.XXXXXX"
	set logFile to progressFile & ".log"

	set progress description to "Setting up Podcast Editor"
	set progress additional description to "Getting started…"
	-- Indeterminate until install.sh reports how many steps there are.
	set progress total steps to -1
	set progress completed steps to 0

	-- Background, so this script keeps running and can draw the bar. nohup
	-- and the redirect mean it survives and leaves a log worth reading.
	do shell script "cd " & quoted form of folderPath & " && PODCUT_PROGRESS_FILE=" & quoted form of progressFile & " nohup /bin/bash ./install.sh > " & quoted form of logFile & " 2>&1 &"

	set totalSteps to 6
	set seenCount to 0
	set finished to false
	set failed to false
	set failureMessage to ""
	set builtAppName to "Podcast Editor"

	repeat until finished
		delay 0.4

		set progressLines to {}
		try
			set progressLines to paragraphs of (do shell script "cat " & quoted form of progressFile)
		on error
			set progressLines to {}
		end try

		-- Only the lines not yet handled, so a long install is not re-parsed
		-- from the top every 0.4 seconds.
		if (count of progressLines) > seenCount then
			repeat with i from (seenCount + 1) to (count of progressLines)
				set theLine to item i of progressLines as text
				if theLine starts with "TOTAL|" then
					set totalSteps to markerValue(theLine) as integer
					set progress total steps to totalSteps
				else if theLine starts with "STEP|" then
					set parsed to parseStep(theLine)
					set progress completed steps to (item 1 of parsed)
					set progress description to (item 2 of parsed)
				else if theLine starts with "INFO|" then
					set progress additional description to markerValue(theLine)
				else if theLine starts with "FAIL|" then
					set failed to true
					set failureMessage to markerValue(theLine)
					set finished to true
				else if theLine starts with "DONE|" then
					set builtAppName to markerValue(theLine)
					set finished to true
				end if
			end repeat
			set seenCount to count of progressLines
		end if

		-- If install.sh died without saying so -- killed, or something that
		-- never reached die() -- stop, rather than spin forever on a bar
		-- that will never move again.
		if not finished then
			if not processRunning("bash ./install.sh") then
				delay 1.0 -- let a last write land before calling it a failure
				if not sawMarker(progressFile, "DONE|") and not sawMarker(progressFile, "FAIL|") then
					set failed to true
					set failureMessage to "Setup stopped before it finished."
					set finished to true
				end if
			end if
		end if
	end repeat

	if failed then
		set progress total steps to 0
		display alert "Setup didn't finish" message failureMessage & return & return & "Nothing important on this Mac was changed. You can open this again to try once more." as critical buttons {"Show the details", "OK"} default button "OK"
		if button returned of result is "Show the details" then
			do shell script "open -a TextEdit " & quoted form of logFile
		end if
		return
	end if

	set progress completed steps to totalSteps
	set builtAppPath to (system attribute "HOME") & "/Applications/" & builtAppName & ".app"

	display alert "Podcast Editor is ready" message "It's in your Applications folder. Open it now, or any time from Spotlight." buttons {"Later", "Open it"} default button "Open it"
	if button returned of result is "Open it" then
		do shell script "open " & quoted form of builtAppPath
	end if
end run

-- The three below are split out so tests can call them without a GUI.
-- They exist because the first version of this inlined the text slicing and
-- used `rest` as a variable name -- a reserved AppleScript term -- which
-- failed only at runtime, inside an applet, where the error went to a
-- dialog nobody was watching. A handler can be called from osascript and
-- asserted on; an inline expression inside `on run` cannot.

on markerValue(theLine)
	-- Everything after the first "|". The payload may itself contain "|",
	-- so this splits once rather than splitting on every bar.
	set barAt to offset of "|" in theLine
	if barAt is 0 then return ""
	if barAt is (length of theLine) then return ""
	return text (barAt + 1) thru -1 of theLine
end markerValue

on parseStep(theLine)
	-- "STEP|3|The models" -> {3, "The models"}
	set payload to markerValue(theLine)
	set barAt to offset of "|" in payload
	if barAt is 0 then return {0, payload}
	set numberPart to text 1 thru (barAt - 1) of payload
	set namePart to ""
	if barAt < (length of payload) then set namePart to text (barAt + 1) thru -1 of payload
	return {numberPart as integer, namePart}
end parseStep

on fileExists(posixPath)
	return (do shell script "test -f " & quoted form of posixPath & " && echo yes || echo no") is "yes"
end fileExists

on processRunning(pattern)
	return (do shell script "pgrep -f " & quoted form of pattern & " >/dev/null 2>&1 && echo yes || echo no") is "yes"
end processRunning

on sawMarker(posixPath, marker)
	return (do shell script "grep -q " & quoted form of ("^" & marker) & " " & quoted form of posixPath & " && echo yes || echo no") is "yes"
end sawMarker
