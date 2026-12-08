package windows

import (
	"os"
	"strings"
	"testing"
)

// Issue #488: a silent installer that reached the NSIS script exited 2 with
// {"phase":"unpacking_application","status":"failed","helperExit":""}.
// NSIS 3.13's File instruction returns EXEC_ERROR on a hard failure and does
// not continue, so a check placed after File /r cannot see that abort.
// WriteUninstaller only sets the error flag and does continue. The two steps
// have to be marked before each instruction, and a silent run without
// /DIAGNOSTICS= still has to leave the same JSON record.
func TestSilentInstallerDistinguishesUnpackFromUninstaller(t *testing.T) {
	source, err := os.ReadFile("Cage.nsi")
	if err != nil {
		t.Fatal(err)
	}
	text := string(source)
	diagnostic := functionBody(t, text, "WriteInstallDiagnostic")
	uninstall := functionBody(t, text, "un.WriteInstallDiagnostic")
	if strings.Contains(uninstall, "Cage-setup-diagnostics.json") {
		t.Fatal("uninstall diagnostics are outside this installer change")
	}
	chosen := strings.Index(diagnostic, "$DiagnosticFile")
	silent := strings.Index(diagnostic, "${Silent}")
	fallback := strings.Index(diagnostic, `$TEMP\Cage-setup-diagnostics.json`)
	if chosen < 0 || silent < 0 || fallback < 0 || chosen > silent || silent > fallback {
		t.Fatal("silent setup without /DIAGNOSTICS= does not keep the same JSON record under TEMP")
	}
	if !strings.Contains(diagnostic, `{"phase":"$InstallPhase","status":"$InstallOutcome","helperExit":"$HelperExit"}`) {
		t.Fatal("diagnostic record no longer reports phase, status, and helperExit")
	}

	section := sectionBody(t, text, `Section "Cage" Main`)
	unpack := strings.Index(section, `StrCpy $HelperExit "unpack_files"`)
	fileWindows := strings.Index(section, `File /r "${APP_DIR}\*"`)
	fileUnix := strings.Index(section, `File /r "${APP_DIR}/*"`)
	uninstaller := strings.Index(section, `StrCpy $HelperExit "write_uninstaller"`)
	write := strings.Index(section, `WriteUninstaller "$StageDir\Uninstall.exe"`)
	if unpack < 0 || fileWindows < 0 || fileUnix < 0 || uninstaller < 0 || write < 0 {
		t.Fatal("payload extraction and WriteUninstaller are not marked as separate steps")
	}
	if !(unpack < fileWindows && fileWindows < fileUnix && fileUnix < uninstaller && uninstaller < write) {
		t.Fatal("unpack_files must be recorded before File /r, and write_uninstaller only after that copy returns")
	}
	aborts := strings.Count(section, `Abort "$(CageSetupUnpack)"`)
	if aborts != 2 {
		t.Fatalf("each step needs its own unpack failure abort, got %d", aborts)
	}
	firstAbort := strings.Index(section, `Abort "$(CageSetupUnpack)"`)
	if firstAbort < fileUnix || firstAbort > uninstaller {
		t.Fatal("the extraction error check must sit between File /r and the uninstaller step")
	}
	secondAbort := strings.LastIndex(section, `Abort "$(CageSetupUnpack)"`)
	if secondAbort < write {
		t.Fatal("WriteUninstaller failure must abort on its own")
	}
	if strings.Contains(section[write:secondAbort], `File /r`) {
		t.Fatal("the uninstaller check still covers payload extraction")
	}
	next := strings.Index(section, `InstallPhase "detecting_webview_runtime"`)
	if next < secondAbort || !strings.Contains(section[secondAbort:next], `StrCpy $HelperExit ""`) {
		t.Fatal("a successful uninstaller write must not leave that step on later phases")
	}
}

func functionBody(t *testing.T, text, name string) string {
	t.Helper()
	marker := "Function " + name + "\n"
	start := strings.Index(text, marker)
	if start < 0 {
		t.Fatalf("missing %s", strings.TrimSpace(marker))
	}
	rest := text[start:]
	end := strings.Index(rest, "\nFunctionEnd")
	if end < 0 {
		t.Fatalf("%s has no FunctionEnd", name)
	}
	return rest[:end]
}

func sectionBody(t *testing.T, text, name string) string {
	t.Helper()
	start := strings.Index(text, name+"\n")
	if start < 0 {
		t.Fatalf("missing %s", name)
	}
	rest := text[start:]
	end := strings.Index(rest, "\nSectionEnd")
	if end < 0 {
		t.Fatalf("%s has no SectionEnd", name)
	}
	return rest[:end]
}

// Endpoint protection can deny GetTempFileName and CreateDirectoryW to the
// installer process on a drive that stays writable for the signed helper
// (docs/windows.md), which left
// {"phase":"creating_staging_directory","helperExit":"cannot_create_staging_directory"}
// without saying which Win32 step failed. The staging step records that step
// and asks the helper for a directory before it aborts.
func TestStagingFailureRecordsWin32StepAndAsksHelper(t *testing.T) {
	source, err := os.ReadFile("Cage.nsi")
	if err != nil {
		t.Fatal(err)
	}
	text := string(source)
	if !strings.Contains(text, "Var StageError") {
		t.Fatal("the staging failure reason needs a script variable")
	}
	section := sectionBody(t, text, `Section "Cage" Main`)
	native := strings.Index(section, `!insertmacro CreateCageStage "$0\" $StageDir`)
	fallback := strings.Index(section, `!insertmacro CreateCageStageFallback "$0\" $StageDir`)
	abort := strings.Index(section, `Abort "$(CageSetupStage)"`)
	if native < 0 || fallback < 0 || abort < 0 || !(native < fallback && fallback < abort) {
		t.Fatal("the helper fallback must run after the native attempt and before the staging abort")
	}
	reason := section[native:abort]
	if !strings.Contains(reason, `cannot_create_staging_directory/$StageError`) {
		t.Fatal("a staging failure must keep the Win32 step in helperExit")
	}
	if !strings.Contains(reason, `${If} $StageError == ""`) {
		t.Fatal("an empty reason must still produce the documented helperExit")
	}

	include, err := os.ReadFile("CageInstallerDirectory.nsh")
	if err != nil {
		t.Fatal(err)
	}
	directory := string(include)
	if !strings.Contains(directory, "?e'") {
		t.Fatal("the native staging attempt must capture the error of its own Win32 call")
	}
	if !strings.Contains(directory, "gettempfilename:") || !strings.Contains(directory, "createdirectory:") {
		t.Fatal("each failing Win32 step must be named in helperExit")
	}
	named := strings.Index(directory, "GetTempFileNameW")
	release := strings.Index(directory, "DeleteFileW")
	claim := strings.Index(directory, `CreateDirectoryW(w "$9"`)
	if named < 0 || release < 0 || claim < 0 || !(named < release && release < claim) {
		t.Fatal("GetTempFileNameW creates the file, so the name must be released before CreateDirectoryW can take it")
	}
	if !strings.Contains(directory, `-Operation create-staging`) {
		t.Fatal("the fallback must use the signed installation helper")
	}
	if !strings.Contains(directory, `${FileExists} "$PLUGINSDIR\installation-files.ps1"`) {
		t.Fatal("the fallback must not run before the helper is unpacked")
	}

	helper, err := os.ReadFile("installation-files.ps1")
	if err != nil {
		t.Fatal(err)
	}
	script := string(helper)
	if !strings.Contains(script, "'recover-rollback', 'create-staging', 'uninstall'") {
		t.Fatal("create-staging must be an accepted helper operation")
	}
	branch := strings.Index(script, "} elseif ($Operation -eq 'create-staging') {")
	uninstall := strings.Index(script, "} else {\n    # The payload list comes from this uninstaller")
	if branch < 0 || uninstall < 0 || branch > uninstall {
		t.Fatal("create-staging must be handled before the uninstall branch")
	}
	if !strings.Contains(script[branch:uninstall], "cage-stage-") {
		t.Fatal("create-staging must use a name the installer never reuses")
	}
}
