#requires -Version 7.0
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$oldVersion = '0.2.5'
$newVersion = '0.2.5'
$repo = 'Lee-xeo/Claude-Cage'
$baseDigest = '89b5218c97a4d8e206f45c780c98ac4849f36f9b4b3fd556ab6447acaef2d480'
$work = Join-Path $env:RUNNER_TEMP 'cage-025-repair-qa'
$target = Join-Path $work 'Cage'
$bin = Join-Path $target 'resources/cage.exe'
$qemu = Join-Path $target 'resources/runtime/qemu/qemu-img.exe'
$regPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ClaudeCage'
if ((Test-Path $work) -or (Test-Path $regPath)) { throw 'Expected an unused hosted Windows user and fixture directory' }
$null = New-Item -ItemType Directory -Path $work
$env:CLAUDE_CAGE_CONFIG = Join-Path $work 'profile/config.json'
$project = Join-Path $work 'shared-project'
$store = Join-Path $work 'guest-data'
$account = 'signedreleaseqa'
$password = [guid]::NewGuid().ToString('N') + 'a8!'
function Assert-Exit([string]$operation) {
  if ($LASTEXITCODE -ne 0) { throw "$operation exited $LASTEXITCODE" }
}
function Hash([string]$p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function Signature([string]$p) {
  $sig = Get-AuthenticodeSignature -LiteralPath $p
  if ($sig.Status -ne 'Valid' -or !$sig.TimeStamperCertificate -or $sig.SignerCertificate.Subject -ne 'CN=LI SHI HAO, O=LI SHI HAO, L=Shanghai, C=CN') { throw "Authenticode verification failed: $(Split-Path $p -Leaf) $($sig.Status)" }
  return [ordered]@{sha256=(Hash $p); status=$sig.Status.ToString(); signer=$sig.SignerCertificate.Subject; timestamp=$sig.TimeStamperCertificate.Subject}
}
function Run-Installer([string]$p,[bool]$update) {
  $argsList = @('/S','/DESKTOPSHORTCUT=0','/STARTMENUSHORTCUT=0')
  # The first install chooses a non-default path. A user launching the repair
  # installer then inherits that registered path, without the updater switch.
  if (!$update) { $argsList += "/D=$target" }
  $process = Start-Process -FilePath $p -ArgumentList $argsList -PassThru
  if (!$process.WaitForExit(300000)) { throw 'Installation timed out' }
  if ($process.ExitCode -ne 0) { throw "Installation exited $($process.ExitCode)" }
  if ((Get-ItemProperty -LiteralPath $regPath).InstallLocation.TrimEnd('\') -ne $target.TrimEnd('\')) { throw 'Registered installation directory changed' }
  return $process.ExitCode
}
function Query([string]$op,$body=$null,[string]$wait='') {
  $a = @('agent','call',$op,'--scope','local')
  if ($wait) { $a += @('--wait',$wait) }
  if ($null -ne $body) {
    $out = ($body|ConvertTo-Json -Compress -Depth 5)| & $bin @a --input -
  } else { $out = & $bin @a }
  Assert-Exit $op
  $reply = ($out|Out-String)|ConvertFrom-Json
  if ($reply.status -eq 'error' -or $reply.data.error) { throw "$op failed: $($reply.error.code)" }
  return $reply.data
}
function Start-Cage {
  $out = (& $bin agent service.start --scope local | Out-String) | ConvertFrom-Json
  Assert-Exit 'service.start'
  if ($out.status -eq 'error') { throw 'Controller did not start' }
}
function File-Id([string]$path) {
  $text = (& fsutil file queryfileid $path | Out-String).Trim()
  Assert-Exit 'NTFS file ID'
  if ($text -notmatch '0x[0-9a-f]{16,}') { throw 'Missing NTFS file ID' }
  return $Matches[0]
}
function Payload([string]$version) {
  $actual = (& $bin version|Out-String).Trim()
  Assert-Exit 'version'
  if ($actual -ne $version) { throw "Expected $version, got $actual" }
  & $bin verify-vm-assets; Assert-Exit 'VM assets'
  & $bin verify-web-assets; Assert-Exit 'Web assets'
}
$oldName = "Cage-$oldVersion-windows-amd64-setup.exe"
$newName = "Cage-$newVersion-windows-amd64-setup.exe"
$oldDir = Join-Path $work 'published-original'
& gh run download 47159480000 -R $repo --name release-windows --dir $oldDir
Assert-Exit 'Original archived installer download'
$candidateDir = Join-Path $work 'candidate'
& gh run download $env:SIGNING_RUN -R $repo --name release-windows --dir $candidateDir
Assert-Exit 'Signed candidate download'
Remove-Item Env:GH_TOKEN
$oldFiles = @(Get-ChildItem $oldDir -Recurse -File -Filter $oldName)
if ($oldFiles.Count -ne 1) { throw 'Unexpected original artifact layout' }
$old = $oldFiles[0].FullName
$oldMeta = Get-Content (Join-Path $oldFiles[0].DirectoryName 'build-metadata.json') -Raw | ConvertFrom-Json
if ($oldMeta.commitSha -ne '6155a610e19adeba3abd56edd8a33cb33fd9d7d3') { throw 'Unexpected original installer source' }
$newFiles = @(Get-ChildItem $candidateDir -Recurse -File -Filter $newName)
if ($newFiles.Count -ne 1) { throw 'Unexpected candidate layout' }
$new = $newFiles[0].FullName
$meta = Get-Content (Join-Path $newFiles[0].DirectoryName 'build-metadata.json') -Raw | ConvertFrom-Json
if ($meta.commitSha -ne $env:CANDIDATE_SOURCE -or $meta.version -ne $newVersion -or $meta.platform -ne 'windows') { throw 'Signed artifact metadata mismatch' }
$oldSignature = Signature $old
$newSignature = Signature $new
if ($oldSignature.sha256 -ne $baseDigest) { throw 'Published baseline checksum mismatch' }
$sums = Get-Content (Join-Path $newFiles[0].DirectoryName 'SHA256SUMS')
if (!($sums -match ('^' + $newSignature.sha256 + '\s+\*?' + [regex]::Escape($newName) + '$'))) { throw 'Candidate hash is absent from SHA256SUMS' }
if ($newSignature.sha256 -eq $oldSignature.sha256) { throw 'Expected two different signed 0.2.5 installers' }
$oldExit = Run-Installer $old $false
Payload $oldVersion
$oldBackend = Signature $bin
$oldFrontend = Signature (Join-Path $target 'Cage.exe')
if ($oldBackend.sha256 -ne '3ecd1237e5282aaefd306707b5827ea2caba80b3c0912dabc03fe21ba8e4f596') { throw 'Installed original backend does not match the published 0.2.5' }
function Verify-PackagedCleanup([bool]$fixed) {
  $binary = [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($bin))
  $bad = '[ -n "$former" ] && sudo rm -f -- "$former"'
  $good = '[ -n "$former" ] || continue' + [char]10 + '    sudo rm -f -- "$former"'
  if ($fixed) {
    if ($binary.Contains($bad) -or !$binary.Contains($good)) { throw 'Installed backend does not contain the corrected guest cleanup' }
  } elseif (!$binary.Contains($bad)) { throw 'Could not confirm the original bug in the installed backend' }
}
Verify-PackagedCleanup $false
& $bin init; Assert-Exit 'Initialize old profile'
Start-Cage
$null = Query 'account.create' @{username=$account;password=$password;confirm_password=$password}
$acc = Query 'account.status'
if (!$acc.exists -or !$acc.unlocked -or $acc.username -ne $account) { throw 'Old account not ready' }
$original = Query 'storage.get'
if ($original.has_environment) { throw 'Unexpected VM in fresh profile' }
$null = Query 'storage.set' @{directory=$store;previous=$original.directory;migrate=$false} '2m'
$location = Query 'storage.get'
if ($location.directory -ne $store) { throw 'Non-default storage selection was not saved' }
$null = New-Item -ItemType Directory -Path $project
$note = Join-Path $project 'previous-note.txt'
[IO.File]::WriteAllText($note,'Synthetic Windows 0.2.5 account and project')
$diskFolder = Join-Path $store 'state/lima/qa-upgrade'
$null = New-Item -Force -ItemType Directory -Path $diskFolder
$disk = Join-Path $diskFolder 'disk'
$raw = Join-Path $work 'old-disk.raw'
$recovered = Join-Path $work 'recovered.raw'
$bytes = [byte[]]::new(4MB)
[Text.Encoding]::UTF8.GetBytes('Synthetic old Cage disk payload').CopyTo($bytes, 256KB)
[IO.File]::WriteAllBytes($raw,$bytes)
& $qemu convert -f raw -O qcow2 $raw $disk; Assert-Exit 'Create old disk with released QEMU'
& $bin stop; Assert-Exit 'Stop old installation'
$inPlace = Join-Path $target 'CageData/upgrade-fixture/note.txt'
$null = New-Item -Force -ItemType Directory -Path (Split-Path $inPlace -Parent)
[IO.File]::WriteAllText($inPlace,'User-owned data under the install folder')
$inPlaceHash = Hash $inPlace
$inPlaceId = File-Id $inPlace
$configBefore = Hash $env:CLAUDE_CAGE_CONFIG
$projectBefore = Hash $note
$diskBefore = Hash $disk
$idBefore = File-Id $disk
$rawBefore = Hash $raw
$newExit = Run-Installer $new $true
if ((Hash $inPlace) -ne $inPlaceHash -or (File-Id $inPlace) -ne $inPlaceId) { throw 'Installer did not preserve in-place CageData' }
$configAfter = Hash $env:CLAUDE_CAGE_CONFIG
$projectAfter = Hash $note
$diskAfter = Hash $disk
$idAfter = File-Id $disk
if ($configBefore -ne $configAfter -or $projectBefore -ne $projectAfter -or $diskBefore -ne $diskAfter -or $idBefore -ne $idAfter) { throw 'Update changed fixture config, project or disk identity/content' }
Payload $newVersion
$frontend = Signature (Join-Path $target 'Cage.exe')
$backend = Signature $bin
if ($backend.sha256 -eq $oldBackend.sha256) { throw 'Same-version installer did not replace the old backend executable' }
if ($frontend.sha256 -eq $oldFrontend.sha256) { throw 'The old signed native application is still installed' }
Verify-PackagedCleanup $true
& $qemu check -f qcow2 $disk; Assert-Exit 'Check same qcow2 after upgrade'
& $qemu convert -f qcow2 -O raw $disk $recovered; Assert-Exit 'Read disk after upgrade'
if ((Hash $recovered) -ne $rawBefore) { throw 'Decoded disk contents differ' }
Start-Cage
$beforeUnlock = Query 'account.status'
if (!$beforeUnlock.exists) { throw 'Old account missing in new installation' }
$null = Query 'account.unlock' @{password=$password}
$password = $null
$acc = Query 'account.status'
if (!$acc.unlocked -or $acc.username -ne $account) { throw 'Failed to unlock the same account' }
if ((Query 'storage.get').directory -ne $store) { throw 'Storage directory changed' }
& $bin stop; Assert-Exit 'Stop upgraded installation'
$r = [ordered]@{
  result='passed';kind='GitHub-hosted Windows Server 2025 x64';guestBootTested=$false;qaRun=$env:GITHUB_RUN_ID;signingRun=$env:SIGNING_RUN;commit=$env:CANDIDATE_SOURCE
  previousVersion=$oldVersion;installedVersion=$newVersion;installationDirectory=$target;registeredDirectory=$true;oldInstallerExitCode=$oldExit;newInstallerExitCode=$newExit
  oldSigningRun='47159480000';oldSource=$oldMeta.commitSha;oldInstaller=$oldSignature;newInstaller=$newSignature;oldFrontend=$oldFrontend;oldBackend=$oldBackend;backendBinaryReplaced=$true;nativeBinaryReplaced=$true;verifiedPatchedCleanupInInstalledBackend=$true;installedFrontend=$frontend;installedBackend=$backend
  installerMode='manual launch, silent UI, inherited registered location, no /UPDATE or /D on second install';retainedInstallFolderDataSHA256=$inPlaceHash;retainedInstallFolderDataNtfsId=$inPlaceId;originalAccountUnlockedWithOriginalPassword=$true;oldConfigSHA256=$configBefore;newConfigSHA256=$configAfter;projectSHA256=$projectAfter;storageChoiceRetained=$true
  qcow2FileSHA256Before=$diskBefore;qcow2FileSHA256After=$diskAfter;ntfsIdBefore=$idBefore;ntfsIdAfter=$idAfter;diskPayloadSHA256=$rawBefore;decodedDiskPayloadMatches=$true
  stopsSuccessful=$true;packagedAssetsVerified=$true;timeUTC=(Get-Date).ToUniversalTime().ToString('o')
}
$r|ConvertTo-Json -Depth 5|Set-Content (Join-Path $env:GITHUB_WORKSPACE 'windows-upgrade.json') -Encoding utf8
Write-Host 'Signed in-place upgrade, existing account login, non-default config/storage, retained project and original NTFS qcow2 with recovered data passed.'
