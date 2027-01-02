"""What the types and functions of Delphi, Free Pascal and common database libraries do.

A type has a tag, such as "query" or "strings", and `EFFECTS` and `SAFE` say
what the members of each tag do. A member that is in neither is reported as
unresolved for the tags in `STRICT`, and for an object without a known type.
"""

from __future__ import annotations

import re

from legacy2mcp.analysis.analyzers.vb6.api import (  # the Windows functions are the same ones
    SAFE_DLL_FUNCTIONS,
    SYSTEM_DLLS,
)


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# -- types ------------------------------------------------------------------

_LIBRARIES = "ado fd ad ib ibc uni my pg ora ms lite z zeos sql pfib fib ibo nx dbisam edb abs asq asqlite sqlite kbmmw ct bde adv sd"


def _named(suffixes: str) -> list[str]:
    return ["t" + library + suffix for library in ["", *_LIBRARIES.split()] for suffix in suffixes.split()]


TYPES: dict[str, str] = {
    **dict.fromkeys(_named("query readonlyquery dataset sqldataset"), "query"),
    **dict.fromkeys(_named("table"), "table"),
    **dict.fromkeys(_named("storedproc storedprocedure"), "proc"),
    **dict.fromkeys(_named("command script sqlscript"), "command"),
    **dict.fromkeys(_named("connection database"), "connection"),
    **dict.fromkeys(_named("transaction"), "transaction"),
    **dict.fromkeys(_named("updatesql"), "updatesql"),
    "tibsql": "command", "tunisql": "command", "tmssql": "command", "tmycommand": "command", "torasql": "command", "tpgsql": "command",
    "tpfibquery": "command", "tfibquery": "command", "tibosql": "command", "tib_query": "query", "tib_cursor": "query",
    "tib_dsql": "command", "tib_connection": "connection", "tib_transaction": "transaction", "tzsqlprocessor": "command",
    "tzsqlmonitor": "object", "tdataset": "dataset", "tdbdataset": "dataset", "tcustomdadataset": "query", "tfdrdbmsdataset": "query",
    "tcustomadodataset": "query", "tcustomsqlquery": "query", "tibcustomdataset": "query", "tfdcustomquery": "query",
    "tfdadaptedataset": "query", "tfddataset": "dataset", "tsimpledataset": "query",
    "tsqlite3connection": "connection", "tpqconnection": "connection", "tibconnection": "connection", "todbcconnection": "connection",
    "tmssqlconnection": "connection", "tsybaseconnection": "connection", "toracleconnection": "connection", "tmysql40connection": "connection",
    "tmysql41connection": "connection", "tmysql50connection": "connection", "tmysql51connection": "connection",
    "tmysql55connection": "connection", "tmysql56connection": "connection", "tmysql57connection": "connection",
    "tmysql80connection": "connection", "tsqlconnector": "connection", "tcustomconnection": "connection", "tfdcustomconnection": "connection",
    "torasession": "connection", "tsession": "object",
    "tclientdataset": "client", "tcustomclientdataset": "client",
    **dict.fromkeys(("tfdmemtable trxmemorydata tkbmmemtable tjvmemorydata tdxmemdata tvirtualtable tmemdataset tbufdataset"
                     " tcxmemdata tmemorydataset").split(), "memory"),
    "tdatasource": "source", "tbindsourcedb": "source", "tdatasetprovider": "source", "tdatalink": "source", "tfielddatalink": "source",
    "tfdbatchmove": "batch", "tbatchmove": "batch",
    **dict.fromkeys(("tdatasetaction", "taction", "tcustomaction", "tbasicaction", "tcontainedaction"), "control"),
    "tstream": "stream",
    "tparams": "params", "tparam": "params", "tparameters": "params", "tparameter": "params", "tfdparams": "params", "tfdparam": "params",
    "tibxsqlda": "params", "tibxsqlvar": "params", "tfdmacros": "macros", "tfdmacro": "macros", "tmacros": "macros", "tmacro": "macros",
    "tfields": "fields", "tdbgrid": "grid", "tdbctrlgrid": "grid", "tdbnavigator": "navigator",
    **dict.fromkeys(("tstrings tstringlist tstringsadapter thashedstringlist twidestrings twidestringlist tansistrings tansistringlist"
                     " ttntstrings ttntstringlist").split(), "strings"),
    "tidhttp": "http", "tnethttpclient": "http", "tnethttprequest": "http", "thttpclient": "http", "tfphttpclient": "http",
    "tfpcustomhttpclient": "http", "thttpsend": "http", "tsslhttp": "http",
    "trestrequest": "rest", "tcustomrestrequest": "rest", "trestclient": "rest settings", "trestresponse": "object",
    "tidsmtp": "smtp", "tidsmtprelay": "smtp", "tsmtpsend": "smtp", "tnmsmtp": "smtp", "tsmtpcli": "smtp", "tidmessage": "object",
    "tidftp": "ftp", "tftpsend": "ftp", "tftpclient": "ftp", "tidtftpclient": "ftp",
    **dict.fromkeys(("tidtcpclient tidudpclient ttcpblocksocket tudpblocksocket tclientsocket ttcpclient tidiohandler tidtcpconnection"
                     " tidconnectionintercept twsocket tcustomwinsocket tserversocket tudpsocket tsocket ttcpsocket").split(), "socket"),
    "twebbrowser": "browser", "tedgebrowser": "browser",
    "tfilestream": "file stream", "tbufferedfilestream": "file stream", "thandlestream": "file stream",
    "tstreamwriter": "file writer", "tstreamreader": "file reader", "ttextwriter": "file writer", "ttextreader": "file reader",
    "tbinarywriter": "file writer", "tbinaryreader": "file reader",
    "text": "text file", "textfile": "text file", "file": "text file", "ttextrec": "text file", "tfilerec": "text file",
    "tinifile": "ini", "tmeminifile": "ini", "tcustominifile": "ini", "tregistryinifile": "ini", "treginifile": "registry",
    "txmlinifile": "ini", "tregistry": "registry", "txmlregistry": "registry",
    "tprocess": "process", "tasyncprocess": "process", "tprocessutf8": "process", "tjvcreateprocess": "process",
    "tzipfile": "zip", "tzipper": "zip", "tunzipper": "zip",
    "tfile": "TFile", "tdirectory": "TDirectory", "tpath": "object",
    "tthread": "thread", "ttask": "thread", "tparallel": "thread", "titask": "thread", "itask": "thread",
    "variant": "ole", "olevariant": "ole", "idispatch": "ole", "twordapplication": "ole", "texcelapplication": "ole", "tolecontainer": "ole",
    "twebactions": "web actions", "twebactionitem": "web action", "twebrequest": "object", "twebresponse": "object", "tisapirequest": "object",
    # What a server gets and answers. The users and groups that an endpoint can change are not among the safe members
    "tendpointcontext": "answer", "tendpointrequest": "answer", "tendpointresponse": "answer", "eemshttperror": "answer",
    "tfdjsondatasetswriter": "answer", "tfdjsondatasetsreader": "answer", "tfdjsondeltaswriter": "answer", "tfdjsondeltasapplyupdates": "deltas",
    "tapplication": "application", "tform": "form", "tcustomform": "form", "tdatamodule": "form", "tframe": "form", "tcustomframe": "form",
    "tservice": "form", "tserviceapplication": "application", "twebmodule": "form", "tcustomwebdispatcher": "form", "twebdatamodule": "form",
    "tquickrep": "report", "tinterfacedobject": "object", "tobject": "any",
}
# Plain values: what is called on one can only be a helper of the library
_VALUES = words(
    "string ansistring widestring unicodestring shortstring utf8string rawbytestring pchar pansichar pwidechar char ansichar widechar integer"
    " longint smallint shortint byte word longword cardinal int64 uint64 nativeint nativeuint dword qword bool boolean bytebool wordbool"
    " longbool single double extended real real48 currency comp tdatetime tdate ttime ttimestamp tguid enum range set tpoint trect tsize"
    " tsmallpoint tcolor thandle hwnd hdc hbitmap hicon hmodule hinst hinstance hkey lparam wparam lresult hresult uint ulong pointer pinteger"
    " pbyte pword pdword tbytes sizeint sizeuint ptrint ptruint tmodalresult tshiftstate tcursor tfontstyles tfontstyle talignment tmessage"
    " tmsg tsearchrec tformatsettings twmkey tsystemtime tfiletime tstartupinfo tprocessinformation tbookmark tbookmarkstr tlocateoptions"
    " tfieldtype tdatasetstate tupdatestatus tupdatekind tupdateaction tupdateresult tmousebutton tcloseaction tgridcoord tgridrect"
    " tgriddrawstate tmsgdlgtype tmsgdlgbuttons treplaceflags file tpointf trectf tsizef talphacolor tfilename pstring lpstr lpctstr lpwstr"
    " nil tcontrolstate towmessage tobjectstate tfieldclass ttypekind twmcommand tversioninfo uint32 int32 int16 uint16 uint8 int8 tcmmessage"
    " twmnotify twmsize twmpaint twmhscroll twmvscroll twmchar twmmouse twmlbuttondown twmlbuttonup twmsyscommand twmcopydata twmtimer"
    " twmerasebkgnd twmgetdlgcode twmnchittest twmmousewheel twmdrawitem twmdropfiles twmendsession twmqueryendsession twmclose twmactivate"
    " twmsettext twmsetcursor twmgetminmaxinfo twmdevicechange twmdpi tcmmouseenter tcmmouseleave tcmdialogkey tcmdialogchar tcmwantspecialkey"
    " tcmhintshow tcmfontchanged tcmenabledchanged tcmtextchanged tcmexit tcmenter tcncommand tcnnotify tcndrawitem tcreateparams"
    " tosversioninfo tosversioninfoex tcopydatastruct tbrowseinfo tshfileinfo tshfileopstruct tlogfont ttextmetric tscrollinfo ttvitem"
    " ttvinsertstruct ttvhittestinfo tlvitem tlvcolumn thditem ttoolinfo tbitmapinfo tbitmapinfoheader tbitmapfileheader tminmaxinfo"
    " twindowplacement tmenuiteminfo ttrackmouseevent tdrawitemstruct tpaintstruct tmemorystatus tsysteminfo tsecurityattributes"
    " tnotifyicondata tformatetc tstgmedium tflashwinfo tdevmode tvsfixedfileinfo tprocessentry32 thintinfo ttransactiondesc tvarrec tvardata"
    " tbusyobj tshellexecuteinfo ttransactionisolation tstringdynarray tintegerdynarray tarray tbytesarray"
).difference(("file", "tarray"))
# In-memory classes of the libraries: nothing here reaches outside the program, except the members in `ANY_MEMBER`
_OBJECTS = words(
    "tpersistent tcomponent tlist tthreadlist tobjectlist tcomponentlist tclasslist tstringstream tmemorystream tbytesstream tstream"
    " tcustommemorystream tresourcestream tstringbuilder tdictionary tobjectdictionary tqueue tstack tobjectqueue tobjectstack tthreadedqueue"
    " torderedlist tcollection tcollectionitem townedcollection tcriticalsection tmultireadexclusivewritesynchronizer tevent tsimpleevent"
    " tmutex tsemaphore tmonitor tinterlocked tstopwatch ttimespan ttimezone tencoding tregex tmatch tmatchcollection tgroup tgroupcollection"
    " tperlregex tjsonobject tjsonarray tjsonvalue tjsonpair tjsonstring tjsonnumber tjsonbool tjsontrue tjsonfalse tjsonnull tjson tjsondata"
    " tjsonparser txmldocument ixmldocument ixmlnode ixmlnodelist tdomdocument tdomnode tdomelement tdomnodelist tdomattr tbitmap tpicture"
    " tgraphic ticon tmetafile tjpegimage tpngimage tpngobject tgifimage tcanvas tfont tbrush tpen tcomparer tequalitycomparer tcharacter"
    " tmath tconvert tnetencoding tbase64encoding tidencodermime tiddecodermime tidhashmessagedigest5 tidhashsha1 tiduri thashmd5 thashsha1"
    " thashsha2 thash trtticontext trttitype trttimethod trttiproperty trttifield tvalue exception eabort econverterror eexternal"
    " edatabaseerror ezipexception eoserror earggumentexception eargumentexception enotimplemented enotsupportedexception einvalidoperation"
    " einvalidop edivbyzero erangeerror eaccessviolation eprogrammererror eargumentoutofrangeexception eargumentnilexception elistnotfound"
    " efcreateerror efopeneerror efilestreamerror ereaderror ewriteerror tcustomapplication tmultipartformdata tidmultipartformdatastream"
    " tidssliohandlersocketopenssl tidattachmentfile tidtext tidcompressorzlib tidcookiemanager tidemailaddresslist tidemailaddressitem tbits"
    " tinterfacelist tinterfacedpersistent tstringlistutf8 tparser tzcompressionstream tzdecompressionstream tcompressionstream"
    " tdecompressionstream tcomobject tautoobject tmsgdata tsyntaxhighlighter tclipboard tscreen tprinter tmouse tmonitorinfo thintwindow"
    " tfielddefs tfielddef tindexdefs tindexdef tcustomattribute tguidhelper tenum tarray tpair tenumerator tenumerable tlanguages tosversion"
    " tcipher tmemory tsingleton tlazy tvirtualinterface tjsonserializer tjsonreader tjsonwriter tjsontextwriter tjsontextreader tstringwriter"
    " tstringreader tdatasetactions tmessagemanager iinterface iunknown interface tdispatchaction trtlcriticalsection tcolumntitle tcolumn"
    " tdbgridcolumns tlistitem tlistitems ttreenode ttreenodes tmenuitem tactionlist tpagecontrol tlistcolumn tlistcolumns tstatuspanel"
    " tstatuspanels timagelist tcustomimagelist taction tcustomaction tbasicaction tcustomactionlist tcontainedaction tcoolband"
    " tfdphysmysqldriverlink tfdphyssqlitedriverlink tfdphysfbdriverlink tfdphysibdriverlink tfdphyspgdriverlink tfdphysmssqldriverlink"
    " tfdphysoracledriverlink tfdguixwaitcursor tfdguixerrordialog tfdschemaadapter tfdstanstoragebinlink tfdstanstoragejsonlink"
    " tfdtableadapter tfdmetainfoquery tcookie tcookiecollection tcomserver twebcontext tbindinglist tbindingslist tstylebook tstylemanager"
)
_CONTROLS = words(
    "tcontrol twincontrol tgraphiccontrol tcustomcontrol tlabel tstatictext tbutton tbitbtn tspeedbutton ttoolbutton tpanel tcustompanel"
    " tedit tcustomedit tlabelededit tmaskedit tmemo trichedit tcustommemo tcheckbox tradiobutton tgroupbox tradiogroup tcheckgroup tcombobox"
    " tcustomcombobox tcomboboxex tlistbox tcustomlistbox tchecklistbox tcolorbox ttabsheet ttabcontrol tpagecontrol tdatetimepicker"
    " tmonthcalendar tcalendar tcalendarpicker ttimepicker timage tshape tbevel tsplitter ttoolbar tstatusbar tcoolbar tcontrolbar"
    " tprogressbar ttrackbar tupdown tspinedit tfloatspinedit tscrollbar tscrollbox ttimer tpopupmenu tmainmenu tmenu ttreeview"
    " tcustomtreeview tlistview tcustomlistview theadercontrol tanimate thotkey tstringgrid tdrawgrid tcustomgrid tcustomdrawgrid"
    " tvaluelisteditor tpaintbox tsavedialog topendialog tselectdirectorydialog tsavepicturedialog topenpicturedialog tcolordialog tfontdialog"
    " tprintdialog tprintersetupdialog tpagesetupdialog tfinddialog treplacedialog tfileopendialog tfilesavedialog ttaskdialog tcommondialog"
    " tapplicationevents tapplicationproperties ttrayicon tballoonhint timagecollection tvirtualimagelist tvirtualimage tdbedit tdbmemo"
    " tdbtext tdbcheckbox tdbcombobox tdblistbox tdbradiogroup tdblookupcombobox tdblookuplistbox tdbimage tdbrichedit tdbchart tchart"
    " tflowpanel tgridpanel trelativepanel tcardpanel tcard tstackpanel tbuttongroup tcategorybuttons tcategorypanelgroup tcategorypanel"
    " tlinklabel tsearchbox tactivityindicator ttoggleswitch tbuttonededit tcolorbutton tarrow ttogglebox tpairsplitter tpairsplitterside"
    " tidletimer tlayout ttabitem trectangle tcircle troundrect tellipse tline tpath3d ttext ttoolbarbutton tcornerbutton tnumberbox tdateedit"
    " ttimeedit tclearingedit tscrollcontent tvertscrollbox thorzscrollbox tgrid tgridlayout tflowlayout tscaledlayout tmultiview texpander"
    " tlistboxitem tcombotrackbar tfloatanimation taniindicator timagecontrol tshadoweffect tglow tblureffect tpopup tpopupbox"
    " tframedscrollbox tscrollbar3d tfilenameedit tdirectoryedit tlistboxheader tdatetimeedit teditbutton tspineditex tfloatspineditex"
    " tsynedit thtmlviewer tcursor tcontrolcanvas tactionmanager tactionmainmenubar tactiontoolbar tstylebook tscreencontrol tdockpanel"
    " tcustomstatictext tcustomlabel tpreviewform tsizegrip tshelltreeview"
).union(("tshelltreeview", "tshelllistview", "tdbgrideh"))
_FIELD_TYPE = re.compile(
    r"t(?:string|widestring|integer|smallint|word|longword|shortint|byte|largeint|float|single|extended|currency|bcd|fmtbcd|ibbcd|ibstring|boolean"
    r"|date|time|datetime|sqltimestamp|blob|memo|widememo|graphic|bytes|varbytes|autoinc|fdautoinc|adautoinc|guid|numeric|binary|variant|aggregate|reference"
    r"|dataset|array|adt|interface|idispatch|ansistring|longint|unicode|oraclelob)?field$"
)
_QUERY_TYPE = re.compile(r"t\w*query$")
TYPES.update({name: "value" for name in _VALUES})
TYPES.update(dict.fromkeys(("tlist", "tobjectlist", "tcomponentlist", "tclasslist", "tthreadlist", "tcollection", "townedcollection", "tinterfacelist"), "container"))
TYPES.update({name: "object" for name in _OBJECTS if name not in TYPES})
TYPES.update({name: "control" for name in _CONTROLS if name not in TYPES})


def type_tag(name: str) -> str | None:
    """The tag of a library's type, given in lower case and without its unit."""
    tag = TYPES.get(name)
    if tag is None:
        tag = "field" if _FIELD_TYPE.match(name) else "query" if _QUERY_TYPE.match(name) else None
    return tag


# `TNotifyEvent`, `TProc`: a type for a routine
ROUTINE_TYPE = re.compile(r"t(?!\w*storedproc)\w*(?:event|proc|procedure|func|function|threadmethod|callback)$")
# Types with macros: `!name` or `&name` in their SQL stands for any other text
MACRO_TYPES = re.compile(r"t(?:fd|ad|uni|my|ora|pg|ms|lite|ibc|sd)[a-z]")

# -- members ----------------------------------------------------------------

DATASETS = frozenset(("query", "table", "proc", "dataset", "client", "memory"))
_FILE = ("file", "write", "", "")
_ERASE = ("file", "write", "delete", "")
_READ = ("file", "read", "", "")
_REGISTRY = ("file", "write", "", "registry")

# (kind, op, verb, detail); a kind that isn't a side effect is handled in body.py
_EDITS = {
    "append": ("edit", "", "insert", ""), "insert": ("edit", "", "insert", ""), "appendrecord": ("edit", "", "insert", ""),
    "insertrecord": ("edit", "", "insert", ""), "edit": ("edit", "", "update", ""), "post": ("edit", "", "update", ""),
    "delete": ("edit", "", "delete", ""), "applyupdates": ("edit", "", "update", ""), "emptytable": ("edit", "", "delete", ""),
    "emptydataset": ("edit", "", "delete", ""), "cleardata": ("edit", "", "delete", ""), "deletetable": ("edit", "", "drop", ""),
    "createtable": ("edit", "", "create", ""), "updaterecord": ("edit", "", "update", ""), "setfields": ("edit", "", "update", ""),
    "updatebatch": ("edit", "", "update", ""), "addindex": ("edit", "", "create", ""), "deleteindex": ("edit", "", "drop", ""),
    "deleterecords": ("edit", "", "delete", ""), "commitupdates": ("safe", "", "", ""), "checkbrowsemode": ("edit", "", "update", ""),
    "batchmove": ("edit", "", "insert", ""), "renametable": ("edit", "", "alter", ""),
}
_RUN = ("run", "", "", "")
_MOVE = ("move", "", "", "")
_QUERY = {
    **_EDITS, **dict.fromkeys(("open", "execsql", "execute", "execquery", "openorexecute", "executedirect", "execsqlscalar", "executescript",
                               "opencursor", "refresh", "requery", "batchexec", "executestatement", "execstatement", "executeall", "executenext",
                               "executestep", "executesql", "validateall"), _RUN),
    "execproc": _RUN, "close": ("close", "", "", ""), "savetofile": _FILE, "loadfromfile": _READ,
    **dict.fromkeys(("first", "last", "next", "prior", "moveby", "locate", "gotobookmark", "findkey", "findnearest", "gotokey", "findfirst",
                     "findnext", "findlast", "findprior", "gotonearest", "locateex", "locatenext"), _MOVE),
}
EFFECTS: dict[str, dict[str, tuple[str, str, str, str]]] = {
    **dict.fromkeys(("query", "table", "proc", "dataset", "client"), _QUERY),
    "command": {**_QUERY, "next": ("safe", "", "", "")},
    "memory": {"applyupdates": _EDITS["applyupdates"], "savetofile": _FILE, "loadfromfile": _READ, "open": ("load", "", "", ""),
               **{name: ("memory", "", "", "") for name in _EDITS if name != "applyupdates"},
               **{name: effect for name, effect in _QUERY.items() if effect == _MOVE}},
    "deltas": {"applyupdates": ("db", "write", "update", "")},
    "connection": {
        **dict.fromkeys(("execsql", "execute", "executedirect", "execsqlscalar", "executeimmediate", "execsqldirect", "executesql", "execproc",
                         "query", "executescript", "queryvalue"), _RUN),
        "applyupdates": ("db", "write", "update", ""), "createdatabase": ("db", "write", "create", ""), "dropdatabase": ("db", "write", "drop", ""),
        "createdb": ("db", "write", "create", ""), "dropdb": ("db", "write", "drop", ""), "deletetable": ("db", "write", "drop", ""),
        "open": ("connect", "", "", ""), "connect": ("connect", "", "", ""),
    },
    "transaction": {},
    "updatesql": {"execsql": ("db", "write", "update", ""), "apply": ("db", "write", "update", "")},
    "batch": {"execute": ("db", "write", "insert", "")},
    "navigator": {"btnclick": ("db", "write", "update", "")},
    "field": {"loadfromfile": ("field", "", "", ""), "loadfromstream": ("field", "", "", ""), "clear": ("field", "", "", ""),
              "assign": ("field", "", "", ""), "assignvalue": ("field", "", "", ""), "setdata": ("field", "", "", ""),
              "savetofile": _FILE, "focuscontrol": ("safe", "", "", "")},
    "http": {
        **dict.fromkeys(("get", "head", "options", "trace", "simpleget", "getasync", "beginget"), ("request", "read", "", "")),
        **dict.fromkeys(("post", "put", "patch", "delete", "simplepost", "formpost", "simpleformpost", "simpleput", "simpledelete", "fileformpost",
                         "simplefileformpost", "streamformpost", "beginpost", "beginput", "beginpatch", "begindelete", "merge",
                         "postasync"), ("request", "write", "", "")),
        **dict.fromkeys(("execute", "dorequest", "httpmethod", "beginexecute", "request", "executerequest"), ("method", "", "", "")),
    },
    "rest": dict.fromkeys(("execute", "executeasync"), ("rest", "", "", "")),
    "smtp": {name: ("email", "write", "send", "") for name in ("send", "quicksend", "sendmail", "maildata", "senddirect", "sendmsg", "open")},
    "ftp": {
        **dict.fromkeys(("put", "delete", "makedir", "removedir", "rename", "storefile", "deletefile", "createdir", "deletedir", "renamefile",
                         "append", "site", "quote"), ("http_out", "write", "", "")),
        **dict.fromkeys(("get", "retrievefile", "getfile"), ("fetch", "", "", "")),
        **dict.fromkeys(("connect", "login", "list", "nlst"), ("http_out", "read", "", "")),
    },
    "socket": {
        **dict.fromkeys(("write", "writeln", "writebuffer", "writestream", "writefile", "sendtext", "sendbuf", "sendstream", "sendstring", "sendbuffer",
                         "sendcmd", "send", "senddata", "sendstr", "sendstreamraw", "sendln", "sendrfcstrings", "broadcast"), ("http_out", "write", "", "")),
        **dict.fromkeys(("connect", "open", "sendandreceive", "connectandgetall"), ("http_out", "unknown", "", "")),
    },
    "browser": {"navigate": ("request", "read", "", ""), "navigate2": ("request", "read", "", ""), "execwb": ("unresolved", "unknown", "", ""),
                "executescript": ("unresolved", "unknown", "", "")},
    "file stream": {"create": ("stream", "", "", ""), "write": _FILE, "writebuffer": _FILE, "copyfrom": _FILE, "savetofile": _FILE,
                    "writedata": _FILE, "writebufferdata": _FILE, "writeansistring": _FILE, "writebyte": _FILE, "writeword": _FILE, "writedword": _FILE,
                    "writecomponent": _FILE, "writecomponentres": _FILE, "writedescendent": _FILE, "writedescendentres": _FILE},
    "stream": dict.fromkeys(("write", "writebuffer", "copyfrom", "writedata", "writebufferdata", "writeansistring", "writestring", "writebyte", "writeword",
                             "writedword", "writeqword", "writecomponent", "writecomponentres", "writedescendent", "writedescendentres", "writeresourceheader"),
                            ("unresolved", "unknown", "", "")),
    "file writer": {"create": ("writer", "", "", ""), "write": _FILE, "writeline": _FILE},
    "file reader": {"create": ("reader", "", "", "")},
    "ini": {**dict.fromkeys(("writestring", "writeinteger", "writebool", "writefloat", "writedate", "writetime", "writedatetime", "writebinarystream",
                             "writeint64", "updatefile"), _FILE), "deletekey": _ERASE, "erasesection": _ERASE, "rename": ("safe", "", "", "")},
    "registry": {**dict.fromkeys(("writestring", "writeinteger", "writebool", "writefloat", "writedate", "writetime", "writedatetime", "writebinarydata",
                                  "writeexpandstring", "writecurrency", "createkey", "movekey", "renamevalue", "savekey", "loadkey", "restorekey", "replacekey",
                                  "putregdata", "writemultistring", "writestringlist"), _REGISTRY),
                 **dict.fromkeys(("deletekey", "deletevalue", "erasesection", "unloadkey"), ("file", "write", "delete", "registry")),
                 "openkey": ("open key", "", "", "")},
    "process": dict.fromkeys(("execute", "run", "terminate"), ("process", "write", "dynamic", "")),
    "zip": {**dict.fromkeys(("extractall", "extract", "add", "open", "extractzipfile", "zipdirectorycontents", "zipfolder", "savetofile", "zipallfiles",
                             "unzipallfiles", "zipfiles", "unzipfiles", "extractfile", "delete"), _FILE)},
    "TFile": {
        **dict.fromkeys(("copy", "move", "replace", "create", "createtext", "createsymlink", "writealltext", "writealllines", "writeallbytes",
                         "appendalltext", "appendtext", "appendalllines", "openwrite", "setattributes", "setcreationtime", "setcreationtimeutc", "setlastaccesstime",
                         "setlastaccesstimeutc", "setlastwritetime", "setlastwritetimeutc", "encrypt", "decrypt"), _FILE),
        "delete": _ERASE, "open": ("stream", "", "", ""), **dict.fromkeys(("readalltext", "readalllines", "readallbytes", "openread", "opentext", "readlines"), _READ),
    },
    "TDirectory": {**dict.fromkeys(("createdirectory", "copy", "move", "setcurrentdirectory", "setattributes", "setcreationtime", "setlastwritetime"), _FILE),
                   "delete": _ERASE},
    "strings": {"savetofile": _FILE},
    "thread": {name: ("safe", "", "", "") for name in ("synchronize", "queue", "forcequeue", "sleep")},
    "report": {**dict.fromkeys(("exporttofile", "exporttofilter"), _FILE)},
}
# A variable of one of these can hold something more special
GENERAL = frozenset(("form", "object", "any", "stream", "thread", "control", "unknown", "file writer"))
# A call that is given a file to fill: `Http.Get(Url, FileStream)`
FILLS = re.compile(r"(?:get|save|write|copy|export|download|retrieve|extract|encode|decode|compress|decompress|fetch|dump|encrypt|decrypt)")
# On an object of any type, also one that isn't known
ANY_MEMBER: dict[str, tuple[str, str, str, str]] = {
    "savetofile": _FILE, "loadfromfile": _READ, "savetostream": ("safe", "", "", ""), "savetoxmlfile": _FILE, "exporttofile": _FILE,
    "exporttohtmlfile": _FILE, "savetopdf": _FILE, "saveas": _FILE, "sendmail": ("email", "write", "send", ""),
}
# `SaveToBitmapFile`, `ExportToFile`: whatever the object is, the name says it
WRITES_FILE = re.compile(r"(?:save|write|export|print)\w*to\w*(?:file|pdf|excel|xlsx?|csv|html|xml|disk)$")
# On an object that is only known to be some part of a component, these still act
DATA_VERBS = re.compile(r"(?:post|postdata|execsql\w*|execproc|execute(?:sql|script|direct|proc)|applyupdates|commitupdates|flushupdates|appendrecord|insertrecord|"
                        r"deleterecord|upload\w*|sendmail\w*|shellexecute|invoke\w*)$")
# On an object whose type is not known because a library gave it: `Items[0].SendCommand`
PART_VERBS = re.compile(r"(?:do|run|exec|execute|save|store|post|send|update|write|apply|process|import|export|commit|call|load|register|sync|upload|download)(?!from)\w*$")
PART_SAFE = words("savetostream savetoclipboardformat updatelistview updatewindowstate loadfromresourcename savetofieldstream")
REPLACES = words("loadfromfile copydataset data xmldata xmlrecords cancelupdates")  # the records of a dataset in memory
# Here a member that isn't listed is reported, not passed over
STRICT = frozenset((*DATASETS, "command", "connection", "updatesql", "http", "rest", "smtp", "ftp", "socket", "browser", "process", "zip", "batch", "answer", "deltas",
                    "TFile", "TDirectory", "ole", "unknown", "report"))
_DATASET_SAFE = (
    " fieldbyname findfield fields fieldvalues fieldcount params parambyname parameters findparam parameterbyname eof bof isempty recordcount"
    " recno active state modified disablecontrols enablecontrols controlsdisabled cancel cancelupdates getbookmark freebookmark bookmark"
    " bookmarkvalid comparebookmarks prepare unprepare unprepared prepared lookup filter filtered filteroptions sql sqls connection database"
    " transaction datasource fielddefs indexdefs fieldlist indexfieldnames indexname indexfields createdataset createblobstream createfields"
    " getfieldnames getindexnames islinkedto updatestatus updatecursorpos cursorposchanged canmodify found clearfields rowsaffected"
    " rows_affected rowaffected getfieldlist macros macrobyname macrocount findmacro setkey editkey setrange setrangestart setrangeend"
    " applyrange cancelrange editrangestart editrangeend updaterecordtypes resync translate defaultfields sort supports nextrecordset"
    " getnextrecordset recordsaffected clonecursor mergechangelog changecount data delta xmldata undolastchange revertrecord fetchall"
    " fetchnext fetchoptions updateoptions formatoptions resourceoptions command commandtext commandtype connectionname options cachedupdates"
    " updatespending tablename storedprocname procedurename storedproc readonly requestlive unidirectional autocalcfields blockreadsize tag"
    " name owner components componentcount findcomponent free destroy create createfmt add clear count assign getdetaillinkfields copyfields"
    " copydataset closeopen abortjob disconnect recordstatus aggregates aggfields groupstate getoptionalparam setoptionalparam setprovider"
    " providername remoteserver getcurrentrecord actualindex getdatasource paramcheck statementtype plan sqltype current handle gencount"
    " fieldindex fieldname fieldnames asstring getenumerator classname clone lastinsertid insertid gotocurrent filename logchanges lockname"
    " keyfields fetch reopen addfielddef checkactive checkinactive updaterecordstatus getsql bookmarksize freenotification beginupdate"
    " endupdate"
)
SAFE = {
    "answer": words(
        "body params method resource basepath headers segments clienthost statuscode contenttype tenant endpointname raisebadrequest raisenotfound"
        " raiseunauthorized raiseforbidden raiseerror raisenotacceptable raiseduplicate raiseinternalerror listadd getlistvalue getlistvaluebyname"
        " getlistcount getlistkey getlistitems"
    ),
    **{tag: words(_DATASET_SAFE) for tag in (*DATASETS, "command")},
    "connection": words(
        "close disconnect connected starttransaction commit rollback begintrans committrans rollbacktrans intransaction ping getfieldnames"
        " gettablenames getprocedurenames getschemanames getindexnames getstoredprocnames params properties connectionstring loginprompt"
        " drivername databasename username cloneconnection online offline commitretaining rollbackretaining defaulttransaction transactions"
        " transaction addtransaction removetransaction datasets datasetcount forceclose checkconnected testconnected closedatasets free"
        " destroy create isolationlevel transactioncount getlastautogenvalue lastinsertid getinsertid catalog hostname password port user"
        " protocol charset name tag owner autocommit reconnect errors cursorlocation openschema closeall dropconnections checkactive"
        " checkinactive abortjob connectionname schemaadapter inited handle fetchoptions updateoptions resourceoptions formatoptions txoptions"
        " getcatalognames gettableinfo assign rdbmskind connectionmetadataintf clientversion serverversion"
        " version sqlhourglass provider mode commandtimeout"),
    "updatesql": words("dataset query sql insertsql modifysql updatesql deletesql refreshsql fetchrowsql setparams connection free destroy create name tag commands"),
    "http": words(
        "request response connect disconnect connected free destroy create iohandler handleredirects readtimeout connecttimeout"
        " protocolversion httpoptions useragent contenttype accept acceptcharset acceptencoding acceptlanguage customheaders customheader"
        " headers document mimetype resultcode resultstring responsecode responsetext proxyparams proxysettings cookiemanager cookies"
        " allowcookies managedio compressor abort cancel clear username password sock protocol keepalive addheader getheader requestheaders"
        " responseheaders requestbody responsestatuscode responsestatustext url name tag owner timeout encodeurlelement"
        " responsetimeout connectiontimeout senddtimeout sendtimeout securesprotocols secureprotocols requestfilename onreceivedata asynchronous client methodstring sourcestream allowredirect"),
    "rest": words("addparameter addbody clearbody params body response client method resource resourcesuffix accept timeout free destroy create name tag resetToDefaults resettodefaults"
                  " addauthparameter addfile createunioncparameterlist createrequestparameters fullrequestbody fullresource url getfullrequesturl assignedvalues"),
    "smtp": words("connect disconnect connected authenticate host port username password authtype usetls iohandler free destroy create useehlo readtimeout connecttimeout"
                  " mailagent helo ehlo verify expandfirst sasl saslmechanisms validateauthlogincapability name tag login logout mailfrom mailto targethost targetport autotls fullssl starttls"
                  " fulltls resultcode resultstring fullresult sock timeout postmessage abort expand noop reset"),
    "ftp": words("disconnect connected changedir changedirup passive transfertype host port username password free destroy create iohandler directorylisting size retrievecurrentdir abort"
                 " readtimeout connecttimeout quit noop logout sock datastream binarymode targethost resultstring resultcode transfertimeout listenTimeout name tag proxysettings usetls dataprotection kill auth"),
    "socket": words("disconnect connected close active host port address readln readbytes readbuffer readstream readstring readchar readlnsplit iohandler socket readtimeout connecttimeout"
                    " receivetext receivebuf receivelength free destroy create boundip boundport bindings binding inputbuffer"
                    " inputbufferisempty currentreadbuffer alldata checkfordisconnect checkfordataonsource recvstring recvpacket recvbufferstr"
                    " recvbuffer recvbufferex recvterminated recvstreamsize recvbyte recvbytes canread canwrite lasterror lasterrordesc bind"
                    " listen accept setlinger setremotesin resolvename getlocalsinip getremotesinip getremotesinport getlocalsinport"
                    " waitingdata waitingdataex purge name tag owner sock ssl connections activeconnections connectiontimeout capture"
                    " intercept reuseaddr createsocket closesocket abortsocket localaddress remoteaddress remoteport remotehost nonblocking"
                    " getsockettype getsocketprotocol enablereuseaddr setsendtimeout setrecvtimeout settimeout defaultencoding maxlinelength family receivebuffer receivestring readablebytes"),
    "browser": words("stop refresh goback goforward document oleobject locationurl locationname busy readystate free destroy create silent visible align url name tag offline controlinterface"
                     " handle parent invalidate setfocus enabled goHome gohome toolbar statusbar"),
    "process": words("executable commandline parameters options output stderr input currentdirectory showwindow environment exitstatus exitcode running waitonexit free destroy create active priority"
                     " addcommand suspend resume name tag closeinput applicationname startupinfo processinfo waitforterminate creationflags"),
    "zip": words("close free destroy create filenames filename filecount fileinfos fileinfo fileinfocount entries indexof isvalid comment outputpath read clear onprogress utf8support name examine"
                 " basedir compressionlevel password"),
    "batch": words("source destination reader writer mode mappings free destroy create optimise name tag options movedcount insertcount updatecount deletecount errorcount readcount writecount"
                   " logfilename statisticsinterval commitcount logfileaction"),
    "TFile": words("exists getattributes getcreationtime getlastaccesstime getlastwritetime getsize getcreationtimeutc getlastwritetimeutc getsymlinktarget"),
    "TDirectory": words("exists getfiles getdirectories getfilesystementries getcurrentdirectory getparent isempty isrelativepath getlogicaldrives getdirectoryroot"
                        " getlastwritetime getcreationtime getattributes"),
    "ini": words("readstring readinteger readbool readfloat readdate readtime readdatetime readbinarystream readsection readsections readsectionvalues"
                 " readsubsections sectionexists valueexists filename free destroy create getstrings setstrings clear encoding autosave readint64"),
    "registry": words("rootkey closekey keyexists valueexists readstring readinteger readbool readfloat readdate readtime readdatetime readbinarydata readcurrency"
                      " openkeyreadonly getvaluenames getkeynames getkeyinfo getdatatype getdatasize getdatainfo access currentpath currentkey hassubkeys lazywrite"
                      " readsection readsections readsectionvalues free destroy create loadkeynames registryconnect lasterror"),
    "ole": words("visible count name"),
    "report": words("prepare dataset page bands free destroy create printersettings preparerecordcount qrprinter"),
    "unknown": frozenset(),
    # Named here so that `with Query, List do Delete(0)` means the list
    "container": words("add delete insert remove clear count items indexof first last exchange move sort pack capacity list extract contains containskey"
                  " trygetvalue addorsetvalue keys values toarray addrange insertrange deleterange reverse push pop peek enqueue dequeue assign ownsobjects"),
}
SAFE["list"] = SAFE["container"]  # `TList<T>`
# Members of every component or object, whatever its type: they change what is on the screen or in memory
COMMON = words(
    "free freeonrelease destroy disposeof classname classtype classparent inheritsfrom instancesize methodname fieldaddress gethashcode"
    " tostring equals afterconstruction beforedestruction setfocus canfocus focused show hide bringtofront sendtoback invalidate repaint"
    " update refresh setbounds enabled visible caption text color left top width height hint showhint tag name font align anchors alignment"
    " parent parentcolor parentfont tabstop taborder cursor items lines itemindex checked state readonly maxlength selstart sellength seltext"
    " selectall clearselection cuttoclipboard copytoclipboard pastefromclipboard beginupdate endupdate canvas clientwidth clientheight"
    " clientrect handle handleallocated handleneeded perform doublebuffered controlcount controls componentcount components findcomponent"
    " findcontrol owner picture bitmap glyph imageindex popupmenu action constraints borderstyle bevelouter bevelinner ctl3d position max min"
    " wordwrap autosize transparent scrollbars clienttoscreen screentoclient controlatpos count sorted clear undo canundo modified hasparent"
    " getparentcomponent getnamepath updateaction executeaction changescale scaleby disablealign enablealign realign repaintall default cancel"
    " modalresult activepage activepageindex pagecount tabindex tabvisible images shortcut down flat numglyphs layout spacing margin stretch"
    " proportional center brush pen shape datasource datafield listsource listfield keyfield keyvalue dropdownrows date time datetime format"
    " kind value minvalue maxvalue increment selected columns rows colcount rowcount col row colwidths rowheights fixedcols fixedrows cells"
    " objects options selection title titles titlefont x y z message"
)
# `Column.Grid.DataSource.DataSet`: what a member with this name gives on any component
DATA_MEMBERS = {"dataset": "dataset", "datasource": "source", "selectedfield": "field", "field": "field"}
# Assigning to one of these acts: (tag, property) -> how
ACTING = {"active": "open", "connected": "connect", "opened": "open"}
SQL_PROPERTIES = {
    "sql": "sql", "commandtext": "sql", "selectsql": "sql", "insertsql": "insertsql", "modifysql": "modifysql", "updatesql": "modifysql",
    "deletesql": "deletesql", "refreshsql": "refreshsql", "fetchrowsql": "refreshsql", "sqls": "insertsql", "sqlscripts": "sql", "script": "sql",
}
TABLE_PROPERTIES = {"tablename": "table", "storedprocname": "proc", "procedurename": "proc", "storedproc": "proc"}
# The type of what a member gives, for the members that matter: (tag, member) -> tag
MEMBERS: dict[tuple[str, str], str] = {
    ("answer", "request"): "answer", ("answer", "response"): "answer",
    **{(tag, name): "field" for tag in (*DATASETS, "command") for name in ("fieldbyname", "findfield")},
    **{(tag, "fields"): "fields" for tag in (*DATASETS, "command")},
    **{(tag, "fieldvalues"): "field values" for tag in DATASETS},
    **{(tag, name): "params" for tag in (*DATASETS, "command", "rest", "updatesql", "connection")
       for name in ("params", "parambyname", "parameters", "findparam", "parameterbyname")},
    **{(tag, name): "macros" for tag in (*DATASETS, "command") for name in ("macros", "macrobyname", "findmacro")},
    **{(tag, name): "connection" for tag in (*DATASETS, "command", "transaction", "updatesql", "batch") for name in ("connection", "database", "defaultdatabase")},
    **{(tag, "transaction"): "transaction" for tag in (*DATASETS, "command")},
    **{("connection", name): "transaction" for name in ("defaulttransaction", "transaction", "transactions")},
    **{(tag, "datasource"): "source" for tag in (*DATASETS, "command", "control", "grid", "navigator")},
    **{(tag, "commandtext"): "value" for tag in DATASETS},
    ("source", "dataset"): "dataset", ("fields", "fieldbyname"): "field", ("fields", "findfield"): "field", ("fields", "fields"): "field",
    ("field", "dataset"): "dataset", ("grid", "selectedfield"): "field", ("grid", "columns"): "grid columns", ("grid columns", "field"): "field",
    ("grid columns", "items"): "grid columns", ("grid", "selectedrows"): "grid rows", ("connection", "datasets"): "dataset",
    ("socket", "iohandler"): "socket", ("socket", "socket"): "socket", ("application", "mainform"): "form", ("grid rows", "delete"): "grid delete",
    ("navigator", "dataset"): "dataset", ("updatesql", "dataset"): "dataset", ("form", "actions"): "web actions", ("web actions", "add"): "web action",
    ("web actions", "items"): "web action", ("form", "response"): "object", ("form", "request"): "object", ("query", "updateobject"): "updatesql", ("updatesql", "commands"): "command",
    **{("object", name): "strings" for name in ("lines", "strings")}, **{("control", name): "strings" for name in ("lines", "items", "strings", "tabs")},
}
FIELD_VALUES = words(
    "value asstring asinteger asfloat ascurrency asboolean asdatetime asdate astime asvariant text newvalue asbcd aslargeint aswidestring aslongword"
    " asansistring asbytes assqltimestamp assingle asextended asunicodestring asguid data asstrings"
)
# After these the user or another event handler can have run
WAITS = words("showmodal processmessages handlemessage")
EVENTS_OF = {
    "open": ("beforeopen", "afteropen", "beforescroll", "afterscroll", "beforeexecute", "afterexecute"),
    "run": ("beforeexecute", "afterexecute"),
    "close": ("beforeclose", "afterclose"),
    "insert": ("beforeinsert", "onnewrecord", "afterinsert", "beforescroll", "afterscroll"),
    "append": ("beforeinsert", "onnewrecord", "afterinsert", "beforescroll", "afterscroll"),
    "appendrecord": ("beforeinsert", "onnewrecord", "afterinsert", "beforepost", "afterpost"),
    "insertrecord": ("beforeinsert", "onnewrecord", "afterinsert", "beforepost", "afterpost"),
    "edit": ("beforeedit", "afteredit"), "post": ("beforepost", "afterpost", "onupdaterecord"), "delete": ("beforedelete", "afterdelete", "beforescroll", "afterscroll"),
    "applyupdates": ("beforeapplyupdates", "afterapplyupdates", "onupdaterecord", "onupdatedata"), "cancel": ("beforecancel", "aftercancel"),
    "refresh": ("beforerefresh", "afterrefresh"), "move": ("beforescroll", "afterscroll"),
}
FORM_EVENTS = {
    "create": ("oncreate",), "createnew": (), "show": ("onshow", "onactivate"), "showmodal": ("onshow", "onactivate", "onclosequery", "onclose", "onhide", "ondeactivate"),
    "close": ("onclosequery", "onclose", "onhide"), "free": ("ondestroy",), "release": ("ondestroy",), "destroy": ("ondestroy",), "hide": ("onhide",),
}
CONTROL_EVENTS = {"click": ("onclick",), "execute": ("onexecute",), "press": ("onclick",), "dblclick": ("ondblclick",)}

# -- functions --------------------------------------------------------------

_KEYS = ("process", "write", "", "keystrokes")
_SHELL = ("shell", "", "", "")
FUNCTIONS: dict[str, tuple[str, str, str, str]] = {
    **dict.fromkeys(("deletefile", "erase", "deletedirectory", "removedir", "removedirectory", "rmdir", "deletefileutf8", "removedirutf8", "deltree", "sysutils.deletefile"), _ERASE),
    **dict.fromkeys(("renamefile", "createdir", "forcedirectories", "copyfile", "copyfileex", "movefile", "movefileex", "rewrite", "mkdir", "filecreate", "filewrite",
                     "blockwrite", "copydirtree", "filesetattr", "filesetdate", "setfileattributes", "createdirectory", "renamefileutf8", "createdirutf8",
                     "forcedirectoriesutf8", "filecreateutf8", "filecopy", "filetruncate", "truncate", "flushfilebuffers", "writeprivateprofilestring", "filesetreadonly",
                     "setfiletime", "replacefile", "shfileoperation", "writeprofilestring", "makedir", "fpmkdir", "fpunlink", "fpchmod", "setendoffile"), _FILE),
    "fileopen": ("open mode", "", "", ""), "createfile": ("file", "unknown", "", ""), "writefile": _FILE, "reset": _READ, "readfile": _READ, "fileread": _READ, "blockread": _READ,
    "append": ("append", "", "", ""), "rename": ("append", "", "", ""),
    "write": ("print", "", "", ""), "writeln": ("print", "", "", ""), "read": ("input", "", "", ""), "readln": ("input", "", "", ""),
    **dict.fromkeys(("shellexecute", "shellexecuteex", "shellexecutew", "shellexecutea", "winexec", "createprocess", "createprocessw", "createprocessa", "createprocessasuser",
                     "createprocesswithlogonw", "executeprocess", "runcommand", "runcommandindir", "runcommandutf8", "opendocument", "openurl", "fpsystem", "shell", "exec",
                     "fpexecv", "fpexecve", "fpexecl", "loadmodule", "_system", "shellopen"), _SHELL),
    **dict.fromkeys(("terminateprocess", "exitwindows", "exitwindowsex", "initiatesystemshutdown", "initiatesystemshutdownex", "fpkill", "settimezoneinformation", "setlocaltime",
                     "setsystemtime", "setenvironmentvariable", "setcomputername"), ("process", "write", "", "the operating system")),
    **dict.fromkeys(("keybd_event", "mouse_event", "sendinput"), _KEYS),
    **dict.fromkeys(("regsetvalue", "regsetvalueex", "regcreatekey", "regcreatekeyex", "savesetting", "regsavekey"), _REGISTRY),
    **dict.fromkeys(("regdeletekey", "regdeletevalue", "regdeletekeyex"), ("file", "write", "delete", "registry")),
    **dict.fromkeys(("mapisendmail", "mapisenddocuments", "sendto", "sendtoex", "sendtoraw", "sendmail"), ("email", "write", "send", "")),
    **dict.fromkeys(("httpgettext", "httpgetbinary", "urldownloadtofile", "downloadfile", "httpgettextsync"), ("fetch", "", "", "")),
    **dict.fromkeys(("httppostbinary", "httpposturl", "httppostfile", "ftpputfile", "internetwritefile"), ("http_out", "write", "", "")),
    **dict.fromkeys(("httpsendrequest", "httpopenrequest", "internetopenurl", "ftpgetfile"), ("http_out", "unknown", "", "")),
    **dict.fromkeys(("createoleobject", "createcomobject", "getactiveoleobject", "createremotecomobject", "cocreateinstance", "createolecomobject"), ("ole", "", "", "")),
    **dict.fromkeys(("getprocaddress", "getprocedureaddress"), ("unresolved", "unknown", "", "")),
}
# Functions of SysUtils, StrUtils, DateUtils, Math, Dialogs, Forms and Windows with no effect outside the program
SAFE_FUNCTIONS = SAFE_DLL_FUNCTIONS | words(
    "abs addr ansichar ansicomparestr ansicomparetext ansicontainsstr ansicontainstext ansiendsstr ansiendstext ansiextractquotedstr"
    " ansiindexstr ansiindextext ansilowercase ansimatchstr ansimatchtext ansipos ansiquotedstr ansireplacestr ansireplacetext"
    " ansireversestring ansirightstr ansileftstr ansimidstr ansisametext ansisamestr ansistartsstr ansistartstext ansistring ansistrpos"
    " ansitoutf8 ansiuppercase ansidequotedstr ansilastchar arccos arcsin arctan arctan2 assert assigned assignfile assign assignprn beep"
    " bcdtostr bcdtocurr begin bool boolean booltostr break byte bytesof bytetype cardinal ceil changefileext changefilepath charinset"
    " charupper charlower charlength chartobyteindex chr close closefile comp comparedate comparedatetime comparemem comparestr comparetext"
    " comparetime comparevalue concat containsstr containstext continue copy cos cosh cot createguid createmessagedialog currency currentyear"
    " currtostr currtostrf date datetimetofiledate datetimetostr datetimetostring datetimetosystemtime datetimetotimestamp datetimetounix"
    " datetostr dayof dayofthemonth dayoftheweek dayoftheyear dayofweek daysbetween daysinmonth daysinyear daysinamonth daysinayear dec"
    " decodedate decodedatefully decodedateday decodetime decodedatetime degtorad delete directoryexists directoryexistsutf8 diskfree disksize"
    " dispose divmod double dynarraysetlength encodedate encodedatetime encodedateweek encodetime endofaday endofamonth endofaweek endofayear"
    " endofthemonth endoftheday endoftheweek endoftheyear endsstr endstext ensurerange eof eoln exceptaddr exceptobject"
    " excludetrailingbackslash excludetrailingpathdelimiter exclude exit exp expandfilename expanduncfilename extended extractfiledir"
    " extractfiledrive extractfileext extractfilename extractfilenameonly extractfilenamewithoutext extractfilepath extractrelativepath"
    " extractshortpathname extractstrings fileage fileclose filedatetodatetime fileexists fileexistsutf8 filegetattr filegetdate"
    " fileisreadonly filepos fileseek filesearch filesize filesizebyname fillchar finalize findclose findfirst findfirstutf8 findnext"
    " findnextutf8 findcloseutf8 findcmdlineswitch floattodecimal floattostr floattostrf floattotext floor flush fmtstr format formatcurr"
    " formatdatetime formatfloat formatmasktext frac freeandnil freemem getapplicationname getappconfigdir getappconfigfile getcurrentdir"
    " getcurrentdirutf8 getdir getenvironmentvariable getenvironmentvariableutf8 gethomepath getlastoserror getlocaleformatsettings"
    " getlocalestr getmem getmemory getparentform gettempdir gettempfilename getusernames guidtostring halt hexstr hi high hourof hoursbetween"
    " hourspan ifthen inc inclmonth include includetrailingbackslash includetrailingpathdelimiter incday inchour incminute incmonth"
    " incmillisecond incsecond incweek incyear indexstr indextext inrange initialize inputbox inputcombo inputquery insert int int64 int64rec"
    " integer interlockeddecrement interlockedincrement interlockedexchange intpower inttohex inttostr ioresult isdate isdelimiter isemptystr"
    " isequalguid isinfinite isleapyear isnan ispathdelimiter issameday istoday isvalidident iszero keysnaturalcompare lastdelimiter ldexp"
    " leftstr length listseparator ln lnxp1 lo loadcursorfromfile loadstr loadstring log10 log2 logn longint longrec longword low lowercase"
    " makeresourcestring makeword makelong makelparam makewparam matchstr matchtext max maxintvalue maxvalue mean messagebox messagedlg"
    " messagedlgpos messagedlgposhelp midstr millisecondof millisecondsbetween min minintvalue minuteof minutesbetween minvalue mod monthof"
    " monthoftheyear monthsbetween move msgbox nativeint nativeuint new newguid newstr nextdayofweek now odd ord oserror outputdebugstring"
    " paramcount paramstr parsesqlident pansichar pbyte pchar pi pointer point pointsequal pos posex power pred promptforfilename ptr"
    " pwidechar qmessagebox quotedstr quoted radtodeg raise raiselastoserror raiselastwin32error random randomfrom randomize randomrange"
    " rawbytestring reallocmem real recodedate recodedatetime recodeday recodehour recodemonth recodetime recodeyear rect registerclass"
    " registerclasses registercomponents reversestring rgb rightstr round roundto samedate samedatetime sametext samestr sametime samevalue"
    " secondof secondsbetween seek seekeof seekeoln selectdirectory setcurrentdir setexceptionmask setlength setlasterror setprecisionmode"
    " setroundmode setstring setthreadlocale setthreadpriority shortcut shortcuttotext showexception showmessage showmessagefmt showmessagepos"
    " showmessagetype simpleroundto sin sincos single sinh sizeof slice smallint soundex splitstring spacetocap sqr sqrt startofaday"
    " startofamonth startofaweek startofayear startofthemonth startoftheday startoftheweek startoftheyear startsstr startstext str strcat"
    " strcomp strcopy strdispose strend stricomp string stringofchar stringreplace stringtoguid strlcat strlcomp strlcopy strlen strlower"
    " strlicomp strnew stroke strpas strpcopy strplcopy strpos strscan strrscan strtobool strtobooldef strtocurr strtocurrdef strtodate"
    " strtodatedef strtodatetime strtodatetimedef strtofloat strtofloatdef strtoint strtoint64 strtoint64def strtointdef strtotime"
    " strtotimedef strupper stuffstring succ succeeded failed sum supports swap syserrormessage systemtimetodatetime systoutf8 tan tanh tdate"
    " tdatetime textpos texttofloat texttoshortcut time timestamptodatetime timetostr tim today tomorrow trim trimleft trimright trunc"
    " trunctodecimal tryencodedate tryencodedatetime tryencodetime trystrtobool trystrtocurr trystrtodate trystrtodatetime trystrtofloat"
    " trystrtoint trystrtoint64 trystrtotime ttime typeinfo uint64 unicodestring uniquestring unixtodatetime unregisterclass unregisterclasses"
    " upcase uppercase utf8decode utf8encode utf8string utf8toansi utf8tostring utf8tosys utf8length utf8copy utf8pos utf8uppercase"
    " utf8lowercase utf8delete utf8insert val vararraycreate vararrayof vararrayhighbound vararraylowbound vararrayredim varastype varclear"
    " vardimcount varisarray varisclear varisempty varisnull varisnumeric varisstr varisordinal varisfloat vartostr vartostrdef vartype"
    " vartodatetime varfromdatetime varcopy variant varnull varcomparevalue wchar weekof weekoftheyear weeksbetween widechar widecharlen"
    " widechartostring widecomparestr widecomparetext widelowercase widesametext widestring widestringtostring wideuppercase word wordpos"
    " wordrec wrap wraptext yearof yearsbetween yearspan yesterday zeromemory copymemory movememory fillmemory abort nil getkeystate"
    " application screen mouse printer clipboard clipbrd formatsettings syslocale randseed exitcode slinebreak lineending getparent"
    " messagebeep callwindowproc defwindowproc getsystemmenu enablemenuitem appendmenu showcursor clipcursor createsolidbrush createcaret"
    " destroycaret hidecaret showcaret setcaretpos textout settextalign setwindowtext getmenu setclasslong getclasslong getscrollinfo"
    " setscrollinfo getscrollpos setscrollpos setscrollrange scrollwindow getupdaterect beginpaint endpaint validaterect offsetrect"
    " inflaterect intersectrect unionrect equalrect ptinrect setrect setrectempty copyrect isrectempty bounds rectwidth rectheight"
    " drawfocusrect draw3dedge extfloodfill floodfill textwidth textheight gettextextentpoint gettextextentpoint32 gettextmetrics savedc"
    " restoredc intersectcliprect excludecliprect selectcliprgn createpalette selectpalette realizepalette deletepalette patblt"
    " setstretchbltmode setviewportorgex setwindoworgex getrvalue getgvalue getbvalue colortorgb colortostring stringtocolor identtocolor"
    " getshadowcolor gethighlightcolor invertcolor newcolor rgbtocolor blue red green cursortostring stringtocursor fontstylestoint"
    " makeobjectinstance freeobjectinstance allocatehwnd deallocatehwnd waitforsingleobject waitforsingleobjectex waitformultipleobjects"
    " createevent setevent resetevent createmutex releasemutex opensemaphore createsemaphore releasesemaphore openmutex openevent"
    " entercriticalsection leavecriticalsection initializecriticalsection deletecriticalsection initcriticalsection donecriticalsection"
    " tryentercriticalsection getexitcodethread getexitcodeprocess openprocess getcurrentthread getcurrentthreadid getthreadid switchtothread"
    " getthreadlocale getlocaleinfo getsystemdefaultlangid getuserdefaultlangid getuserdefaultlcid getsystemdefaultlcid getacp setcodepage"
    " stringcodepage loadlibrary loadlibraryex safeloadlibrary freelibrary loadresource lockresource findresource sizeofresource freeresource"
    " loadimage loadicon loadbitmap destroyicon destroycursor copyimage createbitmap createdibsection getdibits setdibits"
    " getwindowthreadprocessid enumwindows enumchildwindows enumthreadwindows iswindow iswindowenabled gettopwindow getlastactivepopup"
    " getancestor attachthreadinput getkeynametext vkkeyscan keycodetostring olecheck coinitialize coinitializeex couninitialize"
    " oleuninitialize cotaskmemalloc isequaliid classidtoprogid progidtoclassid stringtowidechar olestrtostring olestrtostrvar"
    " widecharlentostring sysallocstring sysfreestring sysstringlen createtoolhelp32snapshot process32first process32next module32first"
    " module32next getversionex checkwin32version win32check win32platform win32majorversion getfileversioninfo getfileversioninfosize"
    " verqueryvalue globalmemorystatus getsysteminfo getsystempowerstatus getfilesize getfiletime filetimetolocalfiletime filetimetosystemtime"
    " filetimetodosdatetime localfiletimetofiletime systemtimetofiletime comparefiletime getfullpathname getshortpathname getlongpathname"
    " searchpath getcurrentdirectory setcurrentdirectory chdir getdrivetype seterrormode getsystemwow64directory getenvironmentstrings"
    " expandenvironmentstrings regenumkeyex regqueryinfokey regconnectregistry regopenkeyex regqueryvalueex regflushkey"
    " getfileinformationbyhandle getfileattributesex filenamecaseinsensitive matchesmask matchesmasklist compareversion databaseerror"
    " databaseerrorfmt dberror getreg isnegativeresult ispositiveresult lstrcmp lstrcmpi lstrlen lstrcpy pointtosmallpoint smallpointtopoint"
    " recreatewnd defaultdrawcolumncell defaultdrawdatacell sleepex disabletaskwindows enabletaskwindows frame3d drawtextex drawtext"
    " setmapmode getmapmode framerect wordcount extractword extractdelimited wordposition getstdhandle makeintresource keystoshiftstate"
    " keydatatoshiftstate vararraylock vararrayunlock dokeydown dokeyup dokeypress doenter doexit mousecoord mousetocell cellrect"
    " showscrollbar ansistrcomp ansistricomp ansistrlcomp ansistrlicomp stralloc strbufsize getclass findclass getnearestcolor stretchdibits"
    " getdib getdibsizes iswindowunicode bringwindowtotop drawtextbidimodeflags userighttoleftalignment openthemedata closethemedata"
    " drawthemebackground isthemeactive htons htonl ntohs ntohl inet_addr inet_ntoa showwindow changebidimodealignment monitorenter"
    " monitorexit registerpropertyeditor registercomponenteditor registerclassalias groupdescendentswith registertest gettextextentexpoint"
    " internetclosehandle internetopen internetreadfile cryptcreatehash crypthashdata cryptgethashparam cryptdestroyhash cryptreleasecontext"
    " freenotification getcomponent variantclear unicodetoutf8 utf8tounicode rawtobytes findglobalcomponent getdefaultprinter invalidaterect"
    " loadkeyboardlayout activatekeyboardlayout getkeyboardlayout getkeyboardlayoutname registerhotkey unregisterhotkey shgetfileinfo"
    " shgetmalloc shgetspecialfolderpath shgetknownfolderpath shautocomplete extracticonex findexecutable assocquerystring dragacceptfiles"
    " dragqueryfile dragfinish dragquerypoint shchangenotify shell_notifyicon getobjecttype widestringlen interlockedcompareexchange"
    " queryperformancecounter gettickcount64 timebeginperiod timeendperiod timesetevent timekillevent getasynckeystate muldiv loword hiword"
    " lobyte hibyte getparentwindow utf16tostring stringtoutf16 lazutf8 tobytes ordinalindex readkey clrscr gotoxy textcolor textbackground"
    " textattr keypressed window delay sound nosound wherex wherey cursoron cursoroff getobjectprop getordprop getstrprop getpropinfo"
    " getpropinfos getproplist getenumname getenumvalue getenumprop getsetprop getfloatprop getvariantprop getint64prop ispublishedprop"
    " typedata gettypedata isstoredprop propistype getmethodprop getdatasetfieldnames extractfieldname varrecs stringtovaluearray dequotestr"
    " dequotedstr decodebase64 encodebase64 decodestring encodestring base64encode base64decode encodestringbase64 decodestringbase64"
    " md5string md5print md5file strmd5 sha1print sha1string urlencode urldecode httpencode httpdecode htmlencode htmldecode encodeurl"
    " decodeurl encodeurlelement decodeurlelement getmodulehandle getmodulename getmodulefilename iconv trimset strtohex hextoint hextobin"
    " bintohex bcdcompare bcdadd bcdsubtract bcdmultiply bcdround vartobcd strtobcd integertobcd rol ror randg stddev variance popnvariance"
    " sumofsquares sumint norm totalvariance cosecant secant cotan hypot numberofdaysinmonth dateof timeof isintervaldate issamemonth"
    " decodedatemonthweek encodedatemonthweek encodedateday isvaliddate isvaliddatetime isvalidtime nthdayofweek datetimetojuliandate"
    " juliandatetodatetime datetimetomodifiedjuliandate datetoiso8601 iso8601todate tryiso8601todate universaltimetolocal localtimetouniversal"
    " getlocaltimeoffset tryparse addexitproc addmodulenotification addterminateproc allocmem dumpexceptionbacktrace dumpstack"
    " getallocmemcount memsize settextbuf setlinebreakstyle settextcodepage defaultsystemcodepage writestr readstr finalizearray typeof"
    " copyarray movearray callstack debugln debuglnenter debuglnexit dbgs dbgout getapplicationicon queryinterface textrect comparefilenames"
    " samefilename expandfilenameutf8 cleanandexpandfilename cleanandexpanddirectory appendpathdelim chomppathdelim trimfilename"
    " filenameisabsolute createrelativepath getallfilesmask extractfilenameutf8 isalpha isdigit isalphanumeric isletter isletterordigit"
    " isnumber isupper islower iswhitespace ispunctuation toupper tolower convertfromutf32 converttoutf32 getnumericvalue widereplacestr"
    " widereplacetext striphotkey allocconsole freeconsole canceldrag gettimezoneinformation freeenvironmentstrings"
)
SYSTEM_LIBRARIES = SYSTEM_DLLS | {"mapi32", "imagehlp", "psapi", "userenv", "wsock32", "ws2_32", "iphlpapi", "netapi32"}
# These hand their first text on as it is, or nearly
SAME_TEXT = words(
    "string ansistring widestring unicodestring utf8string rawbytestring pchar pansichar pwidechar shortstring trim trimleft trimright uppercase lowercase ansiuppercase ansilowercase"
    " utf8encode utf8decode utf8tostring utf8toansi ansitoutf8 systoutf8 utf8tosys variant olevariant vartostr adjustlinebreaks"
)
CONSTANTS = {"slinebreak": "\n", "lineending": "\n", "linebreak": "\n"}
GLOBALS = {
    "application": "application", "screen": "screen", "printer": "object", "clipboard": "object", "mouse": "object", "session": "object", "styleservices": "object", "formatsettings": "value", "output": "console",
    "input": "console", "erroutput": "console", "stdout": "console", "stderr": "console", "decimalseparator": "value", "thousandseparator": "value", "shortdateformat": "value", "longdateformat": "value", "dateseparator": "value",
    "timeseparator": "value", "shorttimeformat": "value", "longtimeformat": "value", "currencystring": "value", "currencydecimals": "value", "hinstance": "value", "maininstance": "value", "ismultithread": "value", "reportmemoryleaksonshutdown": "value",
    "null": "value", "unassigned": "value", "emptyparam": "value", "defaultsystemcodepage": "value", "exitcode": "value", "filemode": "value", "sysutils": "value", "twodigityearcenturywindow": "value",
}
FORM_SAFE = words(
    "active activecontrol activemdichild mdichildcount mdichildren modalresult windowstate formstyle formstate borderstyle bordericons"
    " clientwidth clientheight close closequery release print printscale getformimage focuscontrol defocuscontrol setfocusedcontrol keypreview"
    " menu icon position scaled snapbuffer canvas floating cascade tile arrangeicons next previous showmodal createnew cancelmodal"
    " wantchildkey isshortcut makefullyvisible scrollby scrollinview vertscrollbar horzscrollbar pixelsperinch monitor defaultmonitor"
    " oldcreateorder designsize screensnap transparentcolor alphablend alphablendvalue autoscroll helpfile helpcontext popupparent popupmode"
    " servicename status logmessage terminated reportstatus dependencies displayname interactive startid param win32errcode errcode allowpause"
    " allowstop servicethread controller dispatch actions request response actionbyname action getinterface createparams createwnd destroywnd"
    " wndproc defaulthandler loaded notification paint resize dochange canresize canautosize click dblclick mousedown mousemove mouseup"
    " keydown keyup keypress doenter doexit dockclients docksite dragmode mouseincontrol caption stylename showhint fill touch systemstatusbar"
    " transparency fullscreen topmost bounds beginupdate endupdate invalidaterect showontop isdialogmessage recreate restorecontrolstates"
)
APPLICATION = {
    "createform": "create", "run": "run", "processmessages": "wait", "handlemessage": "wait",
}
