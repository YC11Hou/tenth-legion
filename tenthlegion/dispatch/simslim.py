# SPDX-License-Identifier: MIT
"""Boot iOS simulators without the system services no test or screenshot of ours uses (widgets, wallpaper posters, Siri,
iCloud, Health, Photos analysis,...). A stock boot starts ~200 processes at once and took the Mac's load to 143-155
(09:53); launchd_sim reads per-device overrides from disabled.plist at its start, so they are written while
the device is shut down. Every iOS device of this Mac is covered, by heavylock.py each time the simulator lock is taken:
a stock "iPhone 18 Pro" booted by a script took the load to 467. Label list: MobAI-App/simslim profiles.go,
minus the labels its notes and react-native-harness #304 say a boot, XCUITest, push or web content needs."""
from __future__ import annotations

import os
import plistlib
from pathlib import Path

ROOT = Path("/private/var/tmp")
DEVICES = Path.home() / "Library/Developer/CoreSimulator/Devices"
OFF = """
PosterBoard chronod liveactivitiesd navd
assistant_cdmd assistant_service siriactionsd siriinferenced siriknowledged sirittsd siri.context.service
siri.acousticsignature corespeechd voiced voicebankingd speechmodeltrainingd intelligenceplatformd intelligencecontextd
intelligenceflowd intelligencetasksd generativeexperiencesd knowledgeconstructiond naturallanguaged textunderstandingd
modelcatalogd modelmanagerd mlhostd mlruntimed suggestd parsecd parsec-fbf proactiveeventtrackerd
searchd searchtoold spotlightknowledged spotlightknowledged.updater corespotlightservice
appleaccountd appleaccounttransparencyd appleidsetupd akd amsaccountsd amsengagementd amsondevicestoraged cloudd
cloudphotod ckdiscretionaryd cloudsettingssyncagent bird syncdefaultsd cdpd sosd SecureBackupDaemon TrustedPeersHelper
protectedcloudstorage.protectedcloudkeysyncing icloudmailagent icloudsubscriptionoptimizerd communicationtrustd
appstored appstorecomponentsd itunescloudd itunesstored passd financed videosubscriptionsd musicd
email.maild exchangesyncd dataaccess.dataaccessd calaccessd remindd contactsd contacts.postersyncd peopled
SafariBookmarksSyncAgent Safari.History Safari.passwordbreachd safarifetcherd WebBookmarks.webbookmarksd
familycircled FamilyControlsAgent familynotification askpermissiond asktod ScreenTimeAgent ScreenTimeSettingsAgent
UsageTrackingAgent healthd healthappd healthcontentd healtheventsd healthrecordsd finhealthd homed homeeventsd fitcore
fitcore.session fitnesscoachingd fitnessintelligenced activityawardsd activitysharingd
photoanalysisd photosface mediaanalysisd mediaanalysisd.service mediastream.mstreamd medialibraryd assetsd.nebulad
newsd weatherd Maps.mapssyncd Maps.mapspushd Maps.geocorrectiond maps.destinationd MapKit.SnapshotService jetpackassetd
tipsd gamesaved GameController.gamecontrollerd
identityservicesd ids_simd imautomatichistorydeletionagent imcore.imtransferagent imdpersistence.IMDPersistenceAgent
facetimemessagestored telephonyutilities.callservicesd
rapportd companiond carkitd wcd tvremoted avatarsd stickersd sociallayerd announced findmy.findmylocated
ap.adprivacyd ap.promotedcontentd diagnosticextensionsd feedbackd rtcreportingd securityuploadd geoanalyticsd triald
followupd purplebuddy.budd remotemanagementd RemoteManagementAgent managedassetsd
merchantd coreidvd businessservicesd deviceaccessd replicatord linkd StatusKitAgent countryd mobileassetd
managedconfiguration.passcodenagd
appconduitd brook.brookcompaniond schooltimed nanomapscd bulletindistributord eventkitsyncd companionfindlocallyd
addressbooksyncd companionmessagesd pairedunlockd nanonewscd nanoappregistryd NPKCompanionAgent security.otpaird
companionappd nanosystemsettingsd pairedsyncd
""".split()     # the last three lines: Apple Watch companions, switched on by the runtime on phones that have no watch


def slim(udid, root=ROOT):
    """Write the overrides of device UDID (they count from its next boot); entries already there, launchd's own, are kept.
 Returns True if the file changed."""
    d = Path(root) / f"com.apple.CoreSimulator.SimDevice.{udid}"
    path, have = d / "disabled.plist", {}
    if path.exists():
        have = plistlib.loads(path.read_bytes())
    want = {**have, **{f"com.apple.{x}": True for x in OFF}}
    if want != have:
        d.mkdir(mode=0o700, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(plistlib.dumps(want))
        tmp.chmod(0o644)
        tmp.replace(path)
    return want != have


def slim_all(devices=DEVICES, root=ROOT) -> list:
    """Slim every iOS device found in DEVICES; returns the udids whose file changed. One bad device never stops the rest."""
    out = []
    for p in sorted(Path(devices).glob("*/device.plist")):
        try:
            if ".iOS-" in str(plistlib.loads(p.read_bytes()).get("runtime")) and slim(p.parent.name, root):
                out.append(p.parent.name)
        except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
            continue
    return out
