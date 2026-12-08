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

// Issue #1617: a silent install whose HKCU Uninstall parent is read-only
// still exited 0 with {"phase":"completed","status":"success","helperExit":"0"}.
// WriteRegStr only sets the error flag, and the terminal registration exit
// code was discarded. Files stay in place; the diagnostic must name the
// registration failure instead of reporting overall success.
func TestRegistrationFailureIsNotReportedAsSuccess(t *testing.T) {
	source, err := os.ReadFile("Cage.nsi")
	if err != nil {
		t.Fatal(err)
	}
	section := sectionBody(t, string(source), `Section "Cage" Main`)
	phase := strings.Index(section, `InstallPhase "registering_installation"`)
	completed := strings.Index(section, `InstallPhase "completed"`)
	if phase < 0 || completed < phase {
		t.Fatal("registering_installation must run and must not be the completed phase")
	}
	reg := section[phase:completed]
	writeLoc := strings.Index(reg, `WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"`)
	readLoc := strings.Index(reg, `ReadRegStr $1 HKCU "${UNINSTALL_KEY}" "InstallLocation"`)
	mismatch := strings.Index(reg, `$1 != "$INSTDIR"`)
	helper := strings.Index(reg, `-Action Register'`)
	pop := strings.Index(reg, "Pop $0")
	saved := strings.Index(reg, "StrCpy $R1 $0")
	terminalCheck := strings.Index(reg, "$R1 != 0")
	reasonRegistry := strings.Index(reg, `StrCpy $HelperExit "install_location"`)
	reasonTerminal := strings.Index(reg, `terminal_path:$R1`)
	failed := strings.Index(reg, `StrCpy $InstallOutcome "failed"`)
	abort := strings.Index(reg, `Abort "$(CageSetupRegistration)"`)
	level := strings.Index(reg, "SetErrorLevel 2")
	language := strings.Index(reg, "interface-language")
	if writeLoc < 0 || readLoc < writeLoc || mismatch < readLoc || helper < mismatch {
		t.Fatal("InstallLocation must be read back after it is written and before PATH registration")
	}
	if pop < helper || saved < pop || terminalCheck < saved || language < terminalCheck {
		t.Fatal("terminal registration exit code must be checked before the language helper overwrites it")
	}
	if reasonRegistry < 0 || reasonTerminal < reasonRegistry || failed < reasonTerminal || level < failed || abort < level {
		t.Fatal("registration failure must record install_location and terminal_path, mark the outcome failed, and exit non-zero before abort")
	}
	failPath := reg[reasonRegistry:abort]
	if strings.Contains(failPath, "RMDir") || strings.Contains(failPath, `Delete "$INSTDIR`) {
		t.Fatal("registration failure must leave the published files in place")
	}
	if strings.Contains(failPath, `InstallPhase "completed"`) || strings.Contains(failPath, "SetErrorLevel 0") {
		t.Fatal("registration failure must not report the completed success path")
	}
	successLevel := strings.LastIndex(section, "SetErrorLevel 0")
	if successLevel < completed {
		t.Fatal("a completed registration is no longer the path that exits 0")
	}

	languages, err := os.ReadFile("CageInstallerLanguages.nsh")
	if err != nil {
		t.Fatal(err)
	}
	langText := string(languages)
	for _, lang := range []string{
		"SIMPCHINESE", "TRADCHINESE", "RUSSIAN", "ARABIC", "FARSI", "KOREAN",
		"SPANISH", "BURMESE", "BELARUSIAN", "PASHTO", "DARI", "AMHARIC",
		"SOMALI", "TIGRINYA", "FRENCH",
	} {
		if !strings.Contains(langText, "LangString CageSetupRegistration ${LANG_"+lang+"}") {
			t.Fatalf("missing CageSetupRegistration for %s", lang)
		}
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
