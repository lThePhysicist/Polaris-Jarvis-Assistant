from polaris.skills.apps import AppIndex, CloseApp, OpenApp
from polaris.skills.browser import CloseTabs
from polaris.skills.calc import Calculator
from polaris.skills.cams import ShowCameras
from polaris.skills.claude import AskClaude
from polaris.skills.deeper import DeeperResearch
from polaris.skills.desktop import Hotkey, Screenshot, ScreenshotInfo, TypeText
from polaris.skills.files import OpenFile
from polaris.skills.filemgr import CleanJunk, FileAction, FileChange, FindFiles, LargestFiles, MakeFolder
from polaris.skills.routines import MorningRoutine, StudyMode
from polaris.skills.spotify_skills import SpotifyControl, SpotifyPlay
from polaris.skills.textops import ClipboardTask, Dictation, PageTask
from polaris.skills.windows import WindowLayout
from polaris.skills.teach import ForgetSkill, LearnLastSkill, ListSkills, RecordSkill, TeachSkill
from polaris.skills.hand3d import LaunchHand3D, ViewerCommand, ViewerInspect, ViewerLook
from polaris.skills.face3d import FaceScan
from polaris.skills.voiceid import VoiceEnroll
from polaris.skills.deepresearch import DeepResearch
from polaris.skills.maps import PanMap, ShowMap, ZoomMap
from polaris.skills.media import MediaKey
from polaris.skills.pc import Battery, LockPC, NowPlaying, Privacy, ScreenRecord, SetVolume, SystemStatus
from polaris.skills.pointer import ClickText, Scroll
from polaris.skills.research import QuickResearch
from polaris.skills.route import OpenNavigation, RouteTo
from polaris.skills.screen import ReadScreen
from polaris.skills.system import DateToday, Quit, TimeNow
from polaris.skills.utility import AddNote, Briefing, Forget, ListReminders, ReadNotes, Recall, SetTimer
from polaris.skills.visual import CardNav, OpenItem, ShowImages, ShowNews, StageControl, StageView
from polaris.skills.web import BrowserAction, GoogleSearch, OpenUrl, YoutubeSearch
from polaris.skills.write import WriteDocument
from polaris.skills.youtube import YoutubePlay

class Registry:
    def __init__(self):
        self._skills = {}

    def register(self, skill):
        self._skills[skill.name] = skill

    def get(self, name):
        return self._skills.get(name)

    def catalog(self) -> str:
        """LLM'e gösterilen beceri listesi."""
        lines = []
        for s in self._skills.values():
            params = ", ".join(f"{k}: {v}" for k, v in s.params.items())
            lines.append(f"- {s.name}({params}) -> {s.description}")
        return "\n".join(lines)

def build_registry(cfg, llm, notify, show, on_quit, on_stage, announce, ctx) -> Registry:
    """Yeni beceri eklemek = dosyayı yaz + buraya 1 satır.
    notify: ekrana ilerleme yazısı | show: sahneye kart | on_stage(bool): tam ekranı aç/kapat | announce: sesli duyuru."""
    reg = Registry()
    index = AppIndex()
    launcher = LaunchHand3D(cfg)
    for skill in (OpenApp(index), CloseApp(), CloseTabs(), OpenUrl(), BrowserAction(), YoutubeSearch(), YoutubePlay(), GoogleSearch(),
                  MediaKey(), SetVolume(), NowPlaying(), LockPC(), Privacy(), ScreenRecord(), Battery(), SystemStatus(), TimeNow(), DateToday(), Calculator(),
                  QuickResearch(llm, show, ctx), DeeperResearch(llm, show, ctx), DeepResearch(llm, show, ctx),
                  ShowMap(ctx, llm), ZoomMap(ctx), PanMap(ctx), RouteTo(ctx, llm), OpenNavigation(ctx), ShowCameras(show, ctx),
                  ShowNews(), ShowImages(), StageControl(on_stage), StageView(show, on_stage), CardNav(show), OpenItem(ctx, show),
                  AskClaude(index, on_stage), ReadScreen(llm, on_stage), Scroll(), ClickText(on_stage),
                  SetTimer(announce), ListReminders(), Forget(), Recall(), AddNote(), ReadNotes(), Briefing(cfg),
                  Hotkey(), TypeText(), Screenshot(), ScreenshotInfo(), OpenFile(),
                  FindFiles(ctx, show), LargestFiles(ctx, show), CleanJunk(), FileAction(ctx), FileChange(ctx), MakeFolder(ctx),
                  WindowLayout(), ClipboardTask(llm, show), PageTask(llm, show), Dictation(ctx),
                  SpotifyPlay(), SpotifyControl(),
                  WriteDocument(cfg, llm, notify), launcher, FaceScan(cfg, launcher), VoiceEnroll(),ViewerCommand(), ViewerInspect(llm, show), ViewerLook(llm), Quit(on_quit)):
        reg.register(skill)
    reg.register(MorningRoutine(cfg, reg.get))
    from polaris.skills.scene import AnalyzeScene, CorrectScene, DescribeScene, ExploreItem
    analyzer = AnalyzeScene(llm, ctx, on_stage, show)
    reg.register(analyzer)
    reg.register(DescribeScene(analyzer))
    explore = ExploreItem(llm, ctx, reg)
    reg.register(explore)
    reg.register(CorrectScene(ctx, explore))
    from polaris.skills.think import Think
    reg.register(Think(llm, ctx))
    from polaris.skills import newsfeed
    newsfeed.prewarm()                                   # news cache warm -> the stage opens news instantly
    from polaris.skills.recipes import RunRecipe, SaveRecipe
    reg.register(RunRecipe(reg))
    reg.register(SaveRecipe(reg))
    teach = TeachSkill(llm, reg)
    for sk in (teach, LearnLastSkill(ctx, teach), RecordSkill(ctx), ListSkills(), ForgetSkill()):
        reg.register(sk)
    reg.register(StudyMode(cfg, reg.get, announce))
    return reg