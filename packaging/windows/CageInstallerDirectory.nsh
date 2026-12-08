; PARENT is an absolute directory with a trailing backslash (including at
; drive roots). Return only a directory created by this invocation, or "".
;
; The Win32 step that failed is kept in $StageError together with the error
; from that call, so a failed installation still says why it failed instead of
; reporting the generic "check permissions and free space".
!macro CreateCageStage PARENT OUT
  Push $7
  Push $8
  Push $9
  StrCpy $StageError ""
  StrCpy ${OUT} ""
  ; System::Call's ?e reads GetLastError before the plugin returns, so the
  ; number belongs to this call. A later GetLastError() reports the plugin's
  ; own last error (ERROR_MOD_NOT_FOUND while loading plugins) instead.
  System::Call 'kernel32::GetTempFileNameW(w "${PARENT}", w "nsa", i 0, w .r9) i .r8 ?e'
  Pop $7
  ${If} $8 == 0
    StrCpy $StageError "gettempfilename:$7"
  ${Else}
    ; GetTempFileNameW created a zero-length file under that name, so the name
    ; has to be released before CreateDirectoryW can take it; otherwise that
    ; call fails with ERROR_ALREADY_EXISTS (183) on a writable drive.
    System::Call 'kernel32::DeleteFileW(w "$9") i .r8 ?e'
    Pop $7
    ${If} $8 == 0
      StrCpy $StageError "deletefile:$7"
    ${Else}
      System::Call 'kernel32::CreateDirectoryW(w "$9", p 0) i .r8 ?e'
      Pop $7
      ${If} $8 == 0
        StrCpy $StageError "createdirectory:$7"
      ${Else}
        StrCpy ${OUT} "$9"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $9
  Pop $8
  Pop $7
!macroend

; Endpoint protection can deny GetTempFileName and CreateDirectoryW to this
; installer process while the same folder stays writable for the signed
; PowerShell helper, which is why the native attempt above can fail on a
; writable drive. Ask the helper for a staging directory in the same parent so
; the transaction still moves files on one volume. See docs/windows.md.
!macro CreateCageStageFallback PARENT OUT
  Push $0
  Push $1
  Push $2
  ${If} ${OUT} == ""
  ${AndIf} ${FileExists} "$PLUGINSDIR\installation-files.ps1"
    ; CommandLineToArgvW drops a backslash that precedes the closing quote, so
    ; pass the parent without it; the helper restores the drive root itself.
    StrCpy $2 "${PARENT}" -1
    nsExec::ExecToStack '"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\installation-files.ps1" -Operation create-staging -Target "$2"'
    Pop $0
    Pop $1
    ${If} $0 == 0
    ${AndIf} $1 != ""
      StrCpy ${OUT} $1
    ${Else}
      ; A helper that exits 0 without a path is not a success; keep that
      ; apart from a helper that failed, so the code is not read backwards.
      StrCpy $StageError "$StageError/helper:$0"
      ${If} $1 == ""
        StrCpy $StageError "$StageError/no-output"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $2
  Pop $1
  Pop $0
!macroend

; The fresh-install drive preference requires the same permissions as staging.
!macro PreferWritableInstallParent PARENT DEST
  !insertmacro CreateCageStage "${PARENT}" $1
  ${If} $1 != ""
    ClearErrors
    RMDir "$1"
    ${IfNot} ${Errors}
      StrCpy $INSTDIR "${DEST}"
    ${EndIf}
  ${EndIf}
  ClearErrors
!macroend
