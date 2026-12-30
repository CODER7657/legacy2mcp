"""What the objects and built-in functions of VB6 and VBA do, for `body.py`.

Names are in lower case. An object is known by a short tag (`rs` is a recordset).
A member that isn't listed for a tag is reported as unresolved, not guessed.
"""

from __future__ import annotations

import re


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Declared type or ProgID (without its library's version) -> tag
_TYPES = {
    "conn": "adodb.connection connection",
    "rs": "adodb.recordset recordset recordset2 dao.recordset dao.recordset2 ador.recordset",
    "cmd": "adodb.command",
    "stream": "adodb.stream",
    "docmd": "access.docmd docmd",
    "db": "dao.database database dao.workspace workspace dao.dbengine privdbengine",
    "qdf": "dao.querydef querydef",
    "tdf": "dao.tabledef tabledef",
    "field": "adodb.field dao.field dao.field2 field",
    "catalog": "adox.catalog adox.table",
    "http": "msxml2.xmlhttp msxml2.xmlhttp30 msxml2.xmlhttp40 msxml2.xmlhttp60 msxml2.serverxmlhttp msxml2.serverxmlhttp30"
            " msxml2.serverxmlhttp40 msxml2.serverxmlhttp60 microsoft.xmlhttp winhttp.winhttprequest winhttprequest"
            " xmlhttp xmlhttp30 xmlhttp60 serverxmlhttp serverxmlhttp60",
    "xml": "msxml2.domdocument msxml2.domdocument30 msxml2.domdocument40 msxml2.domdocument60 microsoft.xmldom domdocument"
           " domdocument30 domdocument60 msxml2.freethreadeddomdocument",
    "fso": "scripting.filesystemobject filesystemobject",
    "text": "scripting.textstream textstream",
    "path": "scripting.file scripting.folder",
    "wsh": "wscript.shell wshshell iwshruntimelibrary.wshshell wshshellclass iwshruntimelibrary.iwshshell_class",
    "mail": "outlook.application outlook.mailitem outlook.appointmentitem outlook.meetingitem outlook.namespace"
            " outlook.mapifolder outlook.folder outlook.items outlook.recipient outlook.taskitem",
    "sender": "cdo.message cdonts.newmail msmapi.mapimessages",
    "socket": "mswinsocklib.winsock mswinsock.winsock winsock",
    "inet": "inetctlsobjects.inet inetctls.inet",
    "data": "vb.data msadodclib.adodc adodc msadodc.adodc",
    "store": "collection vba.collection scripting.dictionary dictionary system.collections.arraylist arraylist",
    "form": "form access.form access.report report userform mdiform vb.form msforms.userform",
    "range": "range excel.range",
    "memory": "vbscript.regexp regexp vbscript_regexp_55.regexp"
              " vbscript_regexp_10.regexp vbscript_regexp_55.matchcollection vbscript_regexp_55.match vbscript_regexp_55.submatches"
              " matchcollection match submatches cdo.configuration adodb.parameter"
              " adodb.error adodb.property dao.parameter msscriptcontrol.error stdfont stdpicture ipicturedisp stdole.stdfont"
              " stdole.stdpicture errobject msxml2.ixmldomnode msxml2.ixmldomelement msxml2.ixmldomnodelist ixmldomnode"
              " ixmldomelement ixmldomnodelist",
    "office": "access.application workbook workbooks worksheet worksheets sheets chart chartobject charts pivottable pivottables pivotcache"
              " pivotfield pivotitem querytable listobject listobjects listrow listcolumn shape shapes window windows name names"
              " hyperlink comment document documents selection table tables paragraph bookmark slide slides presentation series"
              " axis validation formatcondition worksheetfunction",
    "ui": "filedialog office.filedialog textbox label combobox listbox checkbox optionbutton commandbutton frame"
          " picturebox image timer menu printer screen togglebutton spinbutton multipage page tabstrip scrollbar"
          " tab tabcontrol access.textbox access.combobox access.listbox access.label"
          " access.commandbutton access.checkbox listitem listitems listview treeview node nodes"
          " columnheader columnheaders toolbar button buttons statusbar panel panels imagelist progressbar commandbar"
          " commandbars commandbarbutton commandbarcontrol commandbarpopup office.commandbar office.commandbarbutton commandbarcombobox office.commandbarcombobox"
          " office.commandbarcontrol office.commandbarpopup office.commandbars office.iribbonui office.iribboncontrol"
          " iribbonui iribboncontrol",
    "value": "string integer long longlong longptr single double currency date boolean byte decimal",
}
_TYPES["control"] = "control controls access.control access.subform subform msforms.control vb.control"
TYPES = {name: tag for tag, names in _TYPES.items() for name in names.split()}
_OFFICE_LIBRARIES = ("excel.", "word.", "powerpoint.")
_UI_LIBRARIES = (
    "vb.", "msforms.", "forms.", "mscomctllib.", "mscomctl.", "mscomctl2.", "comctllib.", "comctl2.", "comctl3.",
    "mscomdlg.", "msflexgridlib.", "mshierarchicalflexgridlib.", "msdatagridlib.", "msdatlistlib.", "msdbgrid.",
    "msdblist.", "tabdlg.", "msmask.", "mscal.", "mschart20lib.", "mschrt20lib.", "picclip.", "threed.", "mci.", "graphlib.",
)
_VERSION = re.compile(r"(?:\.\d+){1,3}$")


def type_tag(name: str | None) -> str | None:
    """The tag of a declared type or ProgID; None when it isn't known or says nothing (`Object`)."""
    if not name:
        return None
    name = _VERSION.sub("", name.lower())
    if name in TYPES:
        return TYPES[name]
    if name.startswith(_OFFICE_LIBRARIES):
        return "office"
    if name.startswith("outlook."):
        return "mail"
    if name.startswith(_UI_LIBRARIES):
        return "ui"
    return None


# (tag, member) -> tag of what it gives
RESULTS = {
    (tag, member): result
    for tag, result, members in (
        ("conn", "rs", "execute openschema"),
        *((tag, "properties", "properties") for tag in ("db", "tdf", "qdf")),
        *((tag, "memory", "errors") for tag in ("conn", "cmd", "rs", "field", "db", "qdf", "tdf")),
        ("cmd", "rs", "execute"),
        ("cmd", "conn", "activeconnection"),
        ("rs", "conn", "activeconnection"),
        ("rs", "field", "fields"),
        ("rs", "rs", "clone openrecordset nextrecordset"),
        ("field", "field", "item"),
        ("db", "rs", "openrecordset"),
        ("db", "db", "workspaces databases opendatabase createdatabase"),
        ("db", "qdf", "querydefs createquerydef"),
        ("db", "tdf", "tabledefs createtabledef"),
        ("qdf", "rs", "openrecordset"),
        ("qdf", "qdf", "item"),
        ("qdf", "memory", "parameters fields"),
        ("cmd", "memory", "parameters"),
        ("tdf", "tdf", "item fields indexes"),
        ("tdf", "rs", "openrecordset"),
        ("data", "rs", "recordset"),
        ("fso", "text", "createtextfile opentextfile"),
        ("fso", "path", "getfile getfolder getdrive createfolder drives"),
        ("path", "text", "openastextstream createtextfile"),
        ("path", "path", "files subfolders parentfolder drive item"),
        ("wsh", "shortcut", "createshortcut"),
        ("wsh", "environment", "environment"),
        ("office", "ui", "filedialog filters commandbars"),
        ("office", "unknown", "vbproject"),
        ("office", "dialog", "dialogs"),
        ("office", "range", "range cells offset resize rows columns usedrange databodyrange currentregion entirerow entirecolumn"
                            " specialcells mergearea activecell headerrowrange totalsrowrange areas referstorange next previous"),
        ("ui", "form", "activeform activereport"),
        ("ui", "control", "activecontrol"),
        ("form", "rs", "recordset recordsetclone"),
        ("form", "control", "controls activecontrol"),
        ("control", "form", "form report parent"),
        ("control", "rs", "recordset"),
    )
    for member in members.split()
}
# Members of these always give the same kind of object again
CLOSED = words("office mail memory ui xml catalog properties environment")

# Tag -> member -> (kind, op, verb, detail). "sql", "saved query" and the other
# words in place of a kind are cases `body.py` handles in code.
_WRITE = ("file", "write", "", "")
_CELLS = ("file", "write", "", "document contents")
_ERASE = ("file", "write", "delete", "")
_TABLE = ("db", "write", "", "")
EFFECTS: dict[str, dict[str, tuple[str, str, str, str]]] = {
    "conn": {"execute": ("sql", "", "", "")},
    "cmd": {"execute": ("command", "", "", "")},
    "qdf": {"execute": ("command", "", "", ""), "openrecordset": ("command", "", "", ""), "delete": ("db", "write", "drop", ""),
            "append": _TABLE},
    "db": {"execute": ("sql", "", "", ""), "openrecordset": ("open", "", "", ""), "createquerydef": ("querydef", "", "", ""),
           "createdatabase": _WRITE, "compactdatabase": _WRITE},
    "tdf": {"append": _TABLE, "delete": ("db", "write", "drop", ""), "refreshlink": _TABLE, "openrecordset": ("source", "", "", "")},
    "catalog": {"create": _TABLE, "append": _TABLE, "delete": ("db", "write", "drop", "")},
    "rs": {
        "open": ("open", "", "", ""), "addnew": ("record", "write", "insert", ""), "edit": ("record", "write", "update", ""),
        "update": ("record", "write", "update", ""), "updatebatch": ("record", "write", "update", ""),
        "delete": ("record", "write", "delete", ""), "save": _WRITE,
    },
    "field": {"appendchunk": ("record", "write", "update", ""), "loadfromfile": ("record", "write", "update", "")},
    "data": {"updaterecord": _TABLE},
    "properties": {"append": _TABLE, "delete": ("db", "write", "drop", "")},
    "http": {"send": ("send", "", "", "")},
    "xml": {"save": _WRITE, "load": ("load", "", "", "")},
    "inet": {"openurl": ("http_out", "read", "", ""), "execute": ("http_out", "unknown", "", "")},
    "socket": {"senddata": ("http_out", "write", "", ""), "connect": ("http_out", "unknown", "", "")},
    "sender": {"send": ("email", "write", "send", "")},
    "dialog": {"show": _WRITE},
    "memory": {"logevent": ("file", "write", "", "event log")},  # `App.LogEvent`
    "mail": {"send": ("email", "write", "send", ""), "save": _WRITE, "saveas": _WRITE, "saveasfile": _WRITE},
    "stream": {"savetofile": _WRITE},
    "fso": {
        **dict.fromkeys(("createtextfile", "copyfile", "movefile", "createfolder", "copyfolder", "movefolder"), _WRITE),
        "deletefile": _ERASE, "deletefolder": _ERASE, "opentextfile": ("opentext", "", "", ""),
    },
    "path": {"copy": _WRITE, "move": _WRITE, "delete": _ERASE, "createtextfile": _WRITE, "openastextstream": ("opentext", "", "", ""),
             "add": _WRITE},
    "text": dict.fromkeys(("write", "writeline", "writeblanklines"), _WRITE),
    "shortcut": {"save": _WRITE},
    "environment": {"remove": ("process", "write", "", "environment variables")},
    "wsh": {
        "run": ("shell", "", "", ""), "exec": ("shell", "", "", ""), "sendkeys": ("process", "write", "", "keystrokes"),
        "logevent": ("file", "write", "", "event log"),
        "regwrite": ("file", "write", "", "registry"), "regdelete": ("file", "write", "delete", "registry"),
    },
    "ui": {"savefile": _WRITE, "executemso": ("unresolved", "unknown", "", ""), "execute": ("unresolved", "unknown", "", "")},
    "office": {
        **dict.fromkeys(("save", "saveas", "saveas2", "savecopyas", "exportasfixedformat", "exportasfixedformat2", "saveasxmldata",
                         "exportxml", "exportxmldata", "checkin", "checkinwithversion", "export"), _WRITE),
        **dict.fromkeys((
            "clear clearcontents clearcomments clearnotes delete insert paste pastespecial cut autofill filldown fillright fillup"
            " fillleft sort replace removeduplicates copyfromrecordset texttocolumns addcomment add2 insertafter insertbefore"
            " undo merge clearhyperlinks acceptall rejectall accept reject typetext typeparagraph typebackspace insertbreak insertfile insertparagraph insertparagraphafter subtotal"
            " consolidate goalseek importxml importxmlmap setvalue addpicture").split(), _CELLS),
        **dict.fromkeys(("sendmail", "sendforreview", "sendfaxoverinternet", "sendmailer"), ("email", "write", "send", "")),
        **dict.fromkeys(("refresh", "refreshall", "refreshtable"), ("unresolved", "unknown", "", "")),
        "close": ("close", "", "", ""), "quit": ("close", "", "", ""), "execute": ("find", "", "", ""), "add": ("add", "", "", ""),
        **dict.fromkeys(("executemso", "registerxll", "evaluate"), ("unresolved", "unknown", "", "")),
        "copy": ("copy", "", "", ""), "text": ("copy", "", "", ""), "move": ("move", "", "", ""), "advancedfilter": ("filter", "", "", ""), "sendkeys": ("process", "write", "", "keystrokes"),
        "followhyperlink": ("process", "write", "", "a linked document"), "follow": ("process", "write", "", "a linked document"),
        "deletesetting": ("file", "write", "delete", "registry"),
    },
    "docmd": {
        "runsql": ("sql", "", "", ""), "openquery": ("saved query", "", "", ""), "deleteobject": ("db", "write", "drop", ""),
        "rename": _TABLE, "copyobject": _TABLE, "copydatabasefile": _WRITE, "outputto": _WRITE, "sendobject": ("email", "write", "send", ""),
        "transfertext": ("transfer", "", "", ""), "transferspreadsheet": ("transfer", "", "", ""),
        "transferdatabase": ("transfer", "", "", ""), "transfersharepointlist": _TABLE, "runcommand": ("access", "", "", ""),
        "domenuitem": ("unresolved", "unknown", "", ""), "runmacro": ("unresolved", "unknown", "", ""),
        "runsavedimportexport": ("unresolved", "unknown", "", ""), "openform": ("form", "", "", ""),
        "openreport": ("form", "", "", ""), "close": ("form", "", "", ""), "openstoredprocedure": ("saved query", "", "", ""),
    },
}

# Members without an effect outside the program; for the tags not here, every other member is one
SAFE = {
    "conn": words("open close begintrans committrans rollbacktrans cancel openschema"),
    "cmd": words("createparameter cancel append refresh"),
    "qdf": words("close refresh createproperty item"),
    "db": words("close begintrans committrans rollback commit opendatabase workspaces databases querydefs tabledefs idle"
                " createtabledef recordsaffected openconnection createworkspace refreshlink item tableexists containers relations"),
    "tdf": words("createfield createindex createproperty fields indexes item refresh"),
    "rs": words("movenext moveprevious movefirst movelast move close find findfirst findnext findlast findprevious seek requery"
                " resync cancelupdate cancelbatch cancel getrows getstring clone nextrecordset supports collect fields item"
                " fillcache"),
    "field": words("item getchunk refresh append delete resync"),
    "data": words("refresh recordset showwhatsnew move updatecontrols"),
    "http": words("open setrequestheader waitforresponse abort settimeouts setoption setcredentials setproxy"
                  " getresponseheader getallresponseheaders overridemimetype setproxycredentials setclientcertificate"
                  " setautologonpolicy"),
    "inet": words("cancel getheader getchunk"),
    "socket": words("close getdata peekdata listen accept bind"),
    "sender": words("addattachment addrelatedbodypart fields item update compose fetch reply replyall forward resolvename"),
    "mail": words("display close createitem getnamespace getdefaultfolder add resolve resolveall logon logoff reply replyall"
                  " forward folders items item find findnext restrict sort session getitemfromid getfolderfromid attachments"
                  " createitemfromtemplate getinspector body recurrencestate folder activeexplorer activeinspector quit getfirst getnext getlast"
                  " createrecipient getshareddefaultfolder pickfolder recipients selection getassociatedappointment"
                  " getrecurrencepattern activate propertyaccessor getproperty stores"),
    "stream": words("open close loadfromfile writetext write read readtext copyto skipline flush seteos cancel"),
    "fso": words("fileexists folderexists driveexists getfile getfolder getdrive getbasename getextensionname getfilename"
                 " getparentfoldername getabsolutepathname buildpath gettempname getspecialfolder getdrivename getfileversion"),
    "path": words("files subfolders item drive parentfolder"),
    "text": words("close readline readall read skip skipline"),
    "wsh": words("popup regread expandenvironmentstrings appactivate specialfolders environment createshortcut"),
    "shortcut": frozenset(),
    "environment": words("item count length"),
    "docmd": words("openmodule opentable openview opendiagram opendataaccesspage closedatabase setwarnings hourglass"
                   " maximize minimize restore movesize gotorecord gotocontrol gotopage findrecord findnext applyfilter setfilter"
                   " setorderby showallrecords requery refreshrecord repaintobject selectobject echo beep cancelevent printout"
                   " showtoolbar setparameter setproperty setdisplayedcategories navigateto locknavigationpane browseto save"
                   " clearmacroerror singlestep addmenu setmenuitem searchforrecord quit"),
    "office": words(
        "select activate worksheetfunction usedrange autofit autofilter calculate calculatefull find findnext findprevious range cells rows columns"
        " offset resize end sheets worksheets workbooks open opentext openxml item specialcells currentregion entirerow"
        " entirecolumn areas intersect union inputbox getopenfilename getsaveasfilename filedialog dialogs show"
        " protect unprotect applycustomlist group ungroup outline unmerge borders borderaround characters"
        " showalldata pivottables pivotfields pivotitems pivotcache pivotcaches createpivottable adddatafield addfields"
        " chartobjects charts seriescollection axes setsourcedata newseries shapes hyperlinks names listobjects listrows"
        " listcolumns comments formatconditions addcolorscale adddatabar addtextbox addshape addchart addchart2 addline"
        " addformcontrol addoleobject modify setelement chartwizard location bringtofront sendtoback setfirstpriority wait"
        " volatile onkey convertformula centimeterstopoints inchestopoints international caller goto repeat"
        " windows scrollrow smallscroll largescroll scrollintoview arrange newwindow freezepanes printout printpreview"
        " printoutasync collapse expand movestart moveend movedown moveup moveleft moveright homekey endkey"
        " extend setrange documents tables paragraphs bookmarks exists sections words sentences styles getobject"
        " address index match vlookup hlookup xlookup sum sumif sumifs countif countifs counta count average max min median mode"
        " round roundup rounddown ceiling floor trim text transpose small large rank stdev var frequency iferror isna iserror"
        " substitute rept clean proper choose lookup norm_inv norminv normsdist percentile quartile rand randbetween"
        " slides presentations placeholders createworksheetfunction dirty calculaterow applytheme"
        " buildfreeform addnodes converttoshape commandbars addins accessvbom removesubtotal"
        " autooutline cleararrows clearoutline showprecedents showdependents showerrors clearformats"
        " copypicture create addtomru checkspelling checkabort run ontime intersects duplicate parent createobject"
    ),
}
ALL_SAFE = words("memory store ui value xml struct")
# Assigning to one of these, or to `Range(..)` itself, fills cells
RANGES = words(
    "range cells offset resize rows columns usedrange databodyrange currentregion entirerow entirecolumn specialcells mergearea"
    " activecell headerrowrange totalsrowrange referstorange next previous"
)
SHEETS = words("sheets worksheets activesheet charts")

# Methods of a control in a form whose file doesn't list its controls
SAFE_CONTROL_METHODS = words(
    "setfocus additem removeitem clear move requery refresh repaint undo dropdown zorder show hide recalc drag item add remove"
    " selected list column itemdata scroll cut copy paste pages controls cls print line circle pset textwidth textheight"
    " setstrings getfirstvisibleline hittest startlabeledit ensurevisible finditem getitem sort gotopage reset popup"
    " listitems listsubitems nodes columnheaders buttons panels tabs selecteditem subitems textmatrix rowdata printform size caption selstart sellength seltext"
)
# Of these, the ones that a control itself doesn't have: `Queue.Add 5` is some other object
NOT_OF_A_CONTROL = words("add remove reset popup sort")
# Members that only read, on an object that isn't known: `x.Item(1)`, `x.Count`
PLAIN_MEMBERS = words(
    "item items count name value text exists keys index key id type length parent caption path fullname getelementbyid"
    " getelementsbytagname getelementsbyclassname getelementsbyname getattribute selectsinglenode selectnodes childnodes"
    " execquery instancesof attributes documentelement children all controls fields properties columns rows cells range submatches firstindex"
)
# Properties whose assignment writes: tag -> names
CONTENT_PROPERTIES = words(
    "value value2 formula formula2 formular1c1 formulaarray formula2r1c1 formulalocal formular1c1local text result content texttodisplay"
)
# What an object without a known type is, going by a member only that kind has
MEMBER_TAGS = {
    member: tag
    for tag, members in (
        ("rs", "movenext movefirst movelast moveprevious addnew eof bof recordcount updatebatch cancelupdate"),
        ("office", "range cells usedrange activesheet worksheets workbooks activeworkbook listobjects entirerow entirecolumn"
                   " currentregion pivottables chartobjects seriescollection numberformat interior horizontalalignment"
                   " activedocument selection documents presentations"),
        ("http", "setrequestheader responsetext responsebody settimeouts setproxy setproxycredentials waitforresponse getallresponseheaders"),
        ("mail", "createitem getnamespace htmlbody"),
        ("fso", "fileexists folderexists opentextfile getextensionname getparentfoldername getabsolutepathname deletefile"),
        ("text", "atendofstream readall readline writeline skipline"),
        ("memory", "ignorecase submatches"),
    )
    for member in members.split()
}

# Functions and statements built into VB, Access and Excel that change nothing outside the program
SAFE_FUNCTIONS = words(
    "abs array asc ascb ascw atn cbool cbyte ccur cdate cdbl cdec choose chr chrb chrw cint clng clnglng clngptr command cos"
    " csng cstr curdir cvar cvdate cverr date dateadd datediff datepart dateserial datevalue day dir doevents environ eof err"
    " error exp fileattr filedatetime filelen filter fix format formatcurrency formatdatetime formatnumber formatpercent"
    " freefile getallsettings getattr getsetting hex hour iif imestatus input inputb inputbox instr instrb instrrev int ipmt irr"
    " isarray isdate isempty iserror ismissing isnull isnumeric isobject join lbound lcase left leftb len lenb loadpicture"
    " loadrespicture loadresstring loadresdata loc lof log ltrim mid midb minute mirr month monthname msgbox now nper npv oct"
    " partition pmt ppmt pv qbcolor rate replace rgb right rightb rnd round rtrim second seek sgn sin sln space spc split sqr str"
    " strcomp strconv string strreverse switch syd tab tan time timer timeserial timevalue trim typename ubound ucase val vartype"
    " weekday weekdayname year varptr strptr objptr beep randomize appactivate chdir chdrive"
    " nz hyperlinkpart buildcriteria guidfromstring stringfromguid plaintext syscmd htmlencode"
    " currentuser codedb getoption setoption refreshdatabasewindow refreshtitlebar isobjectopen"
    " range cells rows columns sheets worksheets workbooks union intersect charts names windows"
    " circle line pset point scale cls refresh show hide move setfocus zorder repaint textwidth textheight scalex scaley"
    " paintpicture popupmenu printform print undo recalc requery widths propertychanged"
)
# Functions of no use as a statement: `Log "saved"` is a procedure of the project
VALUE_FUNCTIONS = words("log fix format filter replace round split join left right mid trim second minute hour day month year")
DOMAIN_FUNCTIONS = words("dlookup dcount dsum dmax dmin davg dfirst dlast dstdev dstdevp dvar dvarp elookup")
# Name -> tag of the object it stands for, unless the project declares it
GLOBALS = {
    "currentdb": "db", "dbengine": "db", "codedb": "db", "docmd": "docmd", "currentproject": "project", "codeproject": "project",
    "application": "office", "err": "memory", "debug": "memory", "app": "memory", "screen": "ui", "printer": "ui",
    "clipboard": "ui", "forms": "forms", "reports": "forms", "userforms": "forms", "vberr": "memory", "tempvars": "memory",
    "userform": "ui", "currentdata": "memory", "vbe": "unknown", "licenses": "memory", "printers": "ui",
    "commandbars": "ui", "controls": "control", "usercontrol": "ui", "extender": "ui", "ambient": "ui", "propbag": "memory",
    **dict.fromkeys(("activeworkbook thisworkbook workbooks worksheets sheets activesheet activecell activewindow activechart"
                     " selection range cells rows columns charts names worksheetfunction activedocument thisdocument documents"
                     " activepresentation presentations windows excel union intersect word").split(), "office"),
}
# `VBA.Trim(x)` is `Trim(x)`
LIBRARY_PREFIXES = words("vba strings interaction conversion datetime filesystem information math financial access")
FILE_STATEMENTS = {
    "kill": _ERASE, "rmdir": ("file", "write", "rmdir", ""), "filecopy": _WRITE, "mkdir": _WRITE, "setattr": _WRITE,
    "savepicture": _WRITE, "savesetting": ("file", "write", "", "registry"), "deletesetting": ("file", "write", "delete", "registry"),
    "sendkeys": ("process", "write", "", "keystrokes"), "exportxml": _WRITE, "importxml": _TABLE,
    "createdatabase": _WRITE, "compactdatabase": _WRITE, "saveastext": _WRITE,
}
# Calls whose target is only known when the program runs
OPAQUE_FUNCTIONS = words(
    "callbyname eval evaluate executeglobal executeexcel4macro loadfromtext ddeinitiate ddepoke ddeexecute dderequest ddesend"
)
# Text functions that keep the SQL in their first argument recognisable
TEXT_FUNCTIONS = words("trim ltrim rtrim cstr replace lcase ucase str format")

# DLL functions that only ask, wait or work on the program's own memory and windows
SAFE_DLL_FUNCTIONS = words(
    "gettickcount gettickcount64 timegettime sleep queryperformancecounter queryperformancefrequency getlocaltime getsystemtime"
    " getusername getcomputername gettemppath gettempfilename getwindowsdirectory getsystemdirectory getversion getversionex"
    " getlasterror formatmessage getmodulehandle getmodulefilename getcurrentprocessid getcurrentthreadid getcurrentprocess"
    " getprivateprofilestring getprivateprofileint getprofilestring getdrivetype getdiskfreespace getdiskfreespaceex"
    " getvolumeinformation getlogicaldrives getlogicaldrivestrings getfileattributes findfirstfile findnextfile findclose"
    " regopenkey regopenkeyex regqueryvalue regqueryvalueex regclosekey regenumkey regenumkeyex regenumvalue"
    " rtlmovememory copymemory zeromemory rtlzeromemory rtlfillmemory globalalloc globalfree globallock globalunlock globalsize"
    " varptr getmem1 getmem2 getmem4 getmem8 putmem1 putmem2 putmem4 putmem8 closehandle"
    " lstrlen lstrlenw lstrcpy lstrcpyn multibytetowidechar widechartomultibyte varptrarray"
    " findwindow findwindowex getwindow getwindowtext getwindowtextlength getclassname getforegroundwindow setforegroundwindow"
    " getactivewindow getdesktopwindow getparent setparent getwindowlong getwindowlongptr setwindowlong setwindowlongptr"
    " getwindowrect getclientrect getcursorpos setcursorpos screentoclient clienttoscreen windowfrompoint setwindowpos"
    " movewindow showwindow iswindowvisible isiconic iszoomed enablewindow drawmenubar getsystemmenu deletemenu removemenu"
    " getsystemmetrics getkeystate getasynckeystate lockwindowupdate invalidaterect updatewindow"
    " redrawwindow setcapture releasecapture setfocus getfocus loadcursor setcursor callwindowproc defwindowproc"
    " setlayeredwindowattributes flashwindow messagebeep playsound sndplaysound beep setwindowrgn createroundrectrgn"
    " createrectrgn createellipticrgn combinergn getdc releasedc getwindowdc createcompatibledc createcompatiblebitmap"
    " deletedc deleteobject selectobject bitblt stretchblt setpixel getpixel setbkmode setbkcolor settextcolor textout drawtext"
    " createfont createfontindirect createpen createsolidbrush getdevicecaps getobject getstockobject moveto movetoex lineto"
    " rectangle ellipse polygon fillrect drawicon drawiconex drawedge drawframecontrol gradientfill alphablend"
    " transparentblt settimer killtimer openclipboard closeclipboard emptyclipboard setclipboarddata getclipboarddata"
    " isclipboardformatavailable registerclipboardformat initcommoncontrols initcommoncontrolsex oleinitialize"
    " cocreateguid stringfromguid2 clsidfromstring iidfromstring getinputstate waitmessage peekmessage getopenfilename getsavefilename"
    " choosecolor choosefont shbrowseforfolder shgetpathfromidlist shgetspecialfolderlocation shgetfolderpath"
    " cotaskmemfree internetgetconnectedstate getasynckeystate getkeyboardstate mapvirtualkey getsyscolor extracticon"
)
# A safe name counts only in the system library it belongs to
SYSTEM_DLLS = words(
    "user32 kernel32 gdi32 advapi32 shell32 winmm ole32 oleaut32 olepro32 comctl32 comdlg32 msimg32 uxtheme wininet"
    " msvbvm60 msvbvm50 vbe6 vbe7 mscoree version shlwapi"
)
# DLL functions that run a program: name -> positions of the command in the arguments
RUN_DLL_FUNCTIONS = {"shellexecute": (2, 3), "winexec": (0,), "createprocess": (0, 1), "shellexecuteex": (99,)}

# A member that sounds like an action, read as a value on an object that isn't known: `If service.DeleteAll Then`
_VERBS = (
    "add append apply approve book clear commit copy create delete drop exec execute export import insert kill move pay post"
    " process publish purge push put register remove rename replace reset run save send set start submit sync truncate update"
    " upload write"
).split()
_ACTION = re.compile("(?:" + "|".join(form for v in _VERBS for form in (v, v.capitalize(), v.upper())) + ")(?=[A-Z_0-9]|$)")
_ACTION_NOUN = re.compile(r"(?:date|time|code|by|on|at|count|no|number|id|name|type|mode|path|flag|text|value|row|col|column|index|status|state)$", re.I)


def sounds_like_action(written: str) -> bool:
    return bool(_ACTION.match(written)) and not _ACTION_NOUN.search(written)


STARTUP_MACROS = words("auto_open autoopen auto_close autoclose autoexec autoexit autonew")

# Events of forms and controls whose file doesn't list the controls (UserForms, Access forms, sheets)
EVENTS = words(
    "click dblclick change afterupdate beforeupdate enter exit gotfocus lostfocus initialize terminate activate deactivate"
    " load unload open close current keydown keyup keypress mousedown mouseup mousemove queryclose timer notinlist updated"
    " beforeinsert afterinsert delete beforedelconfirm afterdelconfirm dirty undo error filter applyfilter resize nodata"
    " format print retreat page scroll spinup spindown dropbuttonclick beforedragover beforedroporpaste addcontrol"
    " removecontrol layout zoom beforeclose beforesave aftersave beforeprint newsheet sheetactivate sheetdeactivate"
    " sheetchange sheetselectionchange sheetcalculate sheetbeforedoubleclick sheetbeforerightclick sheetfollowhyperlink"
    " windowactivate windowdeactivate selectionchange beforedoubleclick beforerightclick calculate followhyperlink"
    " pivottableupdate new addininstall addinuninstall startup quit itemsend newmail newmailex reminder"
)
