"""DataSnap methods and RAD Server resources: routes that no code spells out."""

from __future__ import annotations

import time

import pytest

from legacy2mcp.analysis.analyzers.delphi.syntax import parse

from .support import analyze, effects, flow, reasons, risk

# -- DataSnap ------------------------------------------------------------------

METHODS = """unit Methods;
interface
uses SysUtils, Classes, DB, FireDAC.Comp.Client, DataSnap.DSServer, System.JSON{uses};
type
{types}
  {{$METHODINFO ON}}
  TOrders = class({base})
    Query1: TFDQuery;
{published}
  private
    procedure Hidden;
  protected
    procedure Inner;
  public
{public}
  end;
  {{$METHODINFO OFF}}
implementation
{{$R *.dfm}}
procedure TOrders.Hidden;
begin
  Query1.Delete;
end;
procedure TOrders.Inner;
begin
  Query1.Delete;
end;
{code}
end.
"""
METHODS_FORM = """object Orders: TOrders
  object Query1: TFDQuery
    SQL.Strings = ('select * from orders')
  end
{components}
end
"""
CONTAINER = """unit Container;
interface
uses SysUtils, Classes, DataSnap.DSServer, DataSnap.DSHTTP, DataSnap.DSAuth, Methods;
type
  TContainer = class(TDataModule)
    DSServer1: TDSServer;
    DSServerClass1: TDSServerClass;
    procedure DSServerClass1GetClass(DSServerClass: TDSServerClass; var PersistentClass: TPersistentClass);
    procedure CheckUser(Sender: TObject; const Protocol, Context, User, Password: string; var valid: Boolean; UserRoles: TStrings);
  end;
implementation
{{$R *.dfm}}
procedure TContainer.DSServerClass1GetClass(DSServerClass: TDSServerClass; var PersistentClass: TPersistentClass);
begin
  PersistentClass := {value};
end;
procedure TContainer.CheckUser(Sender: TObject; const Protocol, Context, User, Password: string; var valid: Boolean; UserRoles: TStrings);
begin
{check}
end;
end.
"""
HTTP = "  object Http: TDSHTTPService\n    Server = DSServer1\n{more}  end\n"
CONTAINER_FORM = "object Container: TContainer\n  object DSServerClass1: TDSServerClass\n    OnGetClass = DSServerClass1GetClass\n  end\n{transport}end\n"
READS = "begin\n  Query1.Open;\nend;"


def _method(declared, body=READS):
    """`function Find(Id: Integer): string;` and its body."""
    kind, rest = declared.split(" ", 1)
    return f"    {declared}", f"{kind} TOrders.{rest}\n{body}"


def _snap(tmp_path, *methods, base="TDataModule", value="Methods.TOrders", transport=None, components="", published="", types="", code="", uses="", check="  valid := Ok(User);",
          files=None):
    pairs = [_method(m) if isinstance(m, str) else _method(*m) for m in methods]
    unit = METHODS.format(base=base, published=published, types=types, uses=uses, public="\n".join(p[0] for p in pairs), code="\n".join(p[1] for p in pairs) + code)
    return analyze(tmp_path, {
        "Methods.pas": unit, "Methods.dfm": METHODS_FORM.format(components=components),
        "Container.pas": CONTAINER.format(value=value, check=check),
        "Container.dfm": CONTAINER_FORM.format(transport=HTTP.format(more="") if transport is None else transport), **(files or {}),
    })


def _names(analysis, framework="datasnap"):
    return sorted(e.name for e in analysis.entry_points if e.framework == framework)


def test_a_public_method_of_a_server_class_is_a_route(tmp_path):
    analysis = _snap(tmp_path, "function Find(Id: Integer; const Name: string): string;")
    entry = next(e for e in analysis.entry_points if e.framework == "datasnap")
    assert (entry.kind, entry.name) == ("http_route", "GET /datasnap/rest/TOrders/Find/{Id}/{Name}")
    assert (entry.method, entry.path, entry.handler) == ("GET", "/datasnap/rest/TOrders/Find/{Id}/{Name}", "Methods.pas::TOrders.Find")
    assert entry.file == "Methods.pas" and entry.line > 10
    assert risk(analysis, entry.name) == "read_only"
    assert _names(analysis) == [entry.name]  # not `Hidden`, `Inner` or the handlers of the container


@pytest.mark.parametrize("declared, routes", [
    ("procedure updateOrder(Id: Integer);", ["GET /updateOrder/{Id}", "POST /Order/{Id}"]),
    ("procedure AcceptOrder(Data: TJSONObject);", ["PUT /Order"]),
    ("procedure cancelOrder(Id: Integer);", ["DELETE /Order/{Id}", "GET /cancelOrder/{Id}"]),
    ("procedure updateaddInvoice(Data: TJSONObject);", ["POST /addInvoice"]),
    ("procedure Save(Data: TJSONObject);", ["POST /%22Save%22"]),
    ("procedure Upload(Data: TStream);", ["POST /%22Upload%22"]),
    ("procedure Updated;", ["GET /Updated"]),
    ("procedure update;", ["GET /update"]),
    ("procedure Both(Id: Integer; out Name: string; var Count: Integer);", ["GET /Both/{Id}/{Count}"]),
])
def test_the_verb_of_a_method(tmp_path, declared, routes):
    """A POST to `/Order` runs `updateOrder`, a PUT `acceptOrder` and a DELETE `cancelOrder`."""
    found = _names(_snap(tmp_path, declared))
    assert found == sorted(r.replace(" /", " /datasnap/rest/TOrders/") for r in routes)


def test_a_get_that_changes_data_is_a_write(tmp_path):
    analysis = _snap(tmp_path, ("procedure Clear(Id: Integer);", "begin\n  Query1.Delete;\nend;"), ("procedure Keep;", "begin\n  Query1.Edit;\n  Query1.Post;\nend;"))
    assert risk(analysis, "GET /datasnap/rest/TOrders/Clear") == "high_risk"
    assert risk(analysis, "GET /datasnap/rest/TOrders/Keep") == "low_risk_write"


def test_a_method_without_a_body_is_never_read_only(tmp_path):
    analysis = _snap(tmp_path, "function Find: string;")
    unit = (tmp_path / "Methods.pas").read_text()
    (tmp_path / "Methods.pas").write_text(unit[:unit.index("function TOrders.Find")] + "end.\n")
    analysis = analyze(tmp_path, {})
    assert risk(analysis, "GET /datasnap/rest/TOrders/Find") == "low_risk_write"


@pytest.mark.parametrize("transport, expected", [
    ("  object Tcp: TDSTCPServerTransport\n  end\n", ("message_handler", "TOrders.Find", None)),
    ("", ("message_handler", "TOrders.Find", None)),
    ("  object Web: TDSHTTPWebDispatcher\n    WebDispatch.PathInfo = 'datasnap*'\n  end\n", ("http_route", "GET /datasnap/rest/TOrders/Find", "/datasnap/rest/TOrders/Find")),
    ("  object Web: TDSHTTPService\n    DSContext = 'shop/'\n    RESTContext = 'api'\n  end\n", ("http_route", "GET /shop/api/TOrders/Find", "/shop/api/TOrders/Find")),
])
def test_the_url_comes_from_the_transport(tmp_path, transport, expected):
    """Over TCP alone there is no URL, but the method can still be called from outside."""
    entry, = [e for e in _snap(tmp_path, "function Find: string;", transport=transport).entry_points if e.framework == "datasnap"]
    assert (entry.kind, entry.name, entry.path) == expected


def test_a_transport_made_in_code(tmp_path):
    main = "program Srv;\nuses DataSnap.DSHTTP, Methods, Container;\nvar H: TDSHTTPService;\nbegin\n  H := TDSHTTPService.Create(nil);\nend.\n"
    assert _names(_snap(tmp_path, "function Find: string;", transport="", files={"Srv.dpr": main})) == ["GET /datasnap/rest/TOrders/Find"]


def test_methods_of_a_parent_class_and_events(tmp_path):
    types = "  TBase = class(TDataModule)\n  public\n    function Ping: string;\n    procedure Find; virtual;\n  end;\n"
    analysis = _snap(
        tmp_path, "procedure Find; override;", "procedure Notification(C: TComponent; O: TOperation); override;", base="TBase", types=types,
        published="    procedure Made(Sender: TObject);", components="  OnCreate = Made\n",
        code="\nprocedure TOrders.Made(Sender: TObject);\nbegin\n  Query1.Open;\nend;\nfunction TBase.Ping: string;\nbegin\n  Result := 'ok';\nend;\nprocedure TBase.Find;\nbegin\nend;\n",
    )
    assert _names(analysis) == ["GET /datasnap/rest/TOrders/Find", "GET /datasnap/rest/TOrders/Ping"]


def test_a_server_module_needs_no_registration_that_can_be_read(tmp_path):
    analysis = _snap(tmp_path, "function Find: string;", base="TDSServerModule", value="Choose(1)")
    assert _names(analysis) == ["GET /datasnap/rest/TOrders/Find"]
    assert any("only chosen when the server runs (1 in the code)" in note for note in analysis.scan.notes)


def test_an_unknown_class_is_said_and_not_guessed(tmp_path):
    analysis = _snap(tmp_path, "function Find: string;", value="ClassOf('TOrders')")
    assert _names(analysis) == []
    assert any("only chosen when the server runs" in note for note in analysis.scan.notes)


def test_a_server_class_registered_in_code(tmp_path):
    own = ("unit Own;\ninterface\nuses DataSnap.DSServer, Methods;\ntype\n  TSimple = class(TDSServerClass)\n  public\n    constructor Create(S: TDSServer; C: TPersistentClass);\n  end;\n"
           "implementation\nconstructor TSimple.Create(S: TDSServer; C: TPersistentClass);\nbegin\nend;\nprocedure Start(S: TDSServer);\nbegin\n  TSimple.Create(S, Methods.TOrders);\nend;\nend.\n")
    assert _names(_snap(tmp_path, "function Find: string;", value="nil", files={"Own.pas": own})) == ["GET /datasnap/rest/TOrders/Find"]


def test_the_nearest_class_of_that_name_is_meant(tmp_path):
    """Two servers in one repository, both with the class and unit names of the wizard."""
    for folder, method in (("one", "First"), ("two", "Second")):
        _snap(tmp_path / folder, f"function {method}: string;")
    found = {e.name: e.handler for e in analyze(tmp_path, {}).entry_points if e.framework == "datasnap"}
    assert found == {"GET /datasnap/rest/TOrders/First": "one/Methods.pas::TOrders.First", "GET /datasnap/rest/TOrders/Second": "two/Methods.pas::TOrders.Second"}


def test_both_units_of_a_condition_count(tmp_path):
    """One of the two deletes, and nothing says which one is built."""
    other = "unit Other;\ninterface\nuses Classes, FireDAC.Comp.Client;\ntype\n  TOrders = class(TDataModule)\n    Q: TFDQuery;\n  public\n    procedure Find;\n  end;\nimplementation\nprocedure TOrders.Find;\nbegin\n  Q.Delete;\nend;\nend.\n"
    for number, units in enumerate(("{$IFDEF X}Other{$ELSE}Methods{$ENDIF}", "{$IFDEF X}Methods{$ELSE}Other{$ENDIF}")):
        container = CONTAINER.format(value="TOrders", check="").replace("DSAuth, Methods;", f"DSAuth, {units};")
        analysis = _snap(tmp_path / str(number), "procedure Find;", files={"Other.pas": other, "Container.pas": container})
        assert "high_risk" in [f.risk for f in analysis.flows if f.entry_name == "GET /datasnap/rest/TOrders/Find"], units


def test_a_class_helper_is_not_a_server_class(tmp_path):
    code = "\nprocedure THelp.Extra;\nbegin\nend;\n"
    unit_types = "  TFirst = class\n  end;\n"
    analysis = _snap(tmp_path, "procedure Find;", base="TDSServerModule", types=unit_types, code=code, files={
        "Help.pas": "unit Help;\ninterface\nuses DataSnap.DSServer, Methods;\ntype\n  THelp = class helper for TOrders\n  public\n    procedure Extra;\n  end;\nimplementation\nprocedure THelp.Extra;\nbegin\nend;\nend.\n"})
    assert _names(analysis) == ["GET /datasnap/rest/TOrders/Find"]


def test_a_registered_class_stays_when_another_inherits_from_it(tmp_path):
    child = "unit Child;\ninterface\nuses DataSnap.DSServer, Methods;\ntype\n  TChild = class(TOrders)\n  end;\nimplementation\nend.\n"
    analysis = _snap(tmp_path, "procedure Find;", base="TDSServerModule", files={"Child.pas": child})
    assert _names(analysis) == ["GET /datasnap/rest/TChild/Find", "GET /datasnap/rest/TOrders/Find"]


def test_the_class_parameter_can_have_any_name(tmp_path):
    container = CONTAINER.format(value="Methods.TOrders", check="").replace("PersistentClass: T", "AClass: T").replace("  PersistentClass :=", "  AClass :=")
    assert _names(_snap(tmp_path, "procedure Find;", files={"Container.pas": container})) == ["GET /datasnap/rest/TOrders/Find"]


GET_ID = "begin\n  Query1.Delete;\nend;"


def test_overloads_are_separate_routes(tmp_path):
    analysis = _snap(tmp_path, "procedure Get; overload;", ("procedure Get(Id: Integer); overload;", GET_ID))
    assert _names(analysis) == ["GET /datasnap/rest/TOrders/Get", "GET /datasnap/rest/TOrders/Get/{Id}"]
    assert {f.entry_name: f.risk for f in analysis.flows}["GET /datasnap/rest/TOrders/Get/{Id}"] == "high_risk"


def test_a_private_overload_does_not_hide_the_public_one(tmp_path):
    analysis = _snap(tmp_path, "procedure Get(Id: Integer); overload;", published="  private\n    procedure Get; overload;",
                     code="\nprocedure TOrders.Get;\nbegin\nend;\n")
    assert _names(analysis) == ["GET /datasnap/rest/TOrders/Get/{Id}"]


def test_an_overload_without_a_body_does_not_borrow_one(tmp_path):
    analysis = _snap(tmp_path, "procedure Get; overload;\n    procedure Get(X: Integer); overload;")
    unit = (tmp_path / "Methods.pas").read_text()
    start = unit.index("procedure TOrders.Get;")
    (tmp_path / "Methods.pas").write_text(unit[:start] + "procedure TOrders.Get;\n" + READS + "\nend.\n")
    analysis = analyze(tmp_path, {})
    assert {f.entry_name: f.risk for f in analysis.flows} == {
        "GET /datasnap/rest/TOrders/Get": "read_only", "GET /datasnap/rest/TOrders/Get/{X}": "low_risk_write",
    }


@pytest.mark.parametrize("value, expected", [("'x'", "/x/rest/TOrders/Find"), ("FromFile", None)])
def test_a_context_set_in_code(tmp_path, value, expected):
    main = f"program Srv;\nuses DataSnap.DSHTTP, Methods, Container;\nvar H: TDSHTTPService;\nbegin\n  H := TDSHTTPService.Create(nil);\n  H.DSContext := {value};\nend.\n"
    analysis = _snap(tmp_path, "function Find: string;", transport="", files={"Srv.dpr": main})
    assert [e.path for e in analysis.entry_points if e.framework == "datasnap"] == [expected]


def test_each_transport_made_in_code_has_its_own_context(tmp_path):
    main = ("program Srv;\nuses DataSnap.DSHTTP, Methods, Container;\nvar A, B: TDSHTTPService;\nbegin\n  A := TDSHTTPService.Create(nil);\n  A.DSContext := 'x';\n"
            "  B := TDSHTTPService.Create(nil);\n  B.DSContext := 'y';\nend.\n")
    analysis = _snap(tmp_path, "function Find: string;", transport="", files={"Srv.dpr": main})
    assert _names(analysis) == ["GET /x/rest/TOrders/Find", "GET /y/rest/TOrders/Find"]


LOGIN = "  object Login: TDSAuthenticationManager\n    OnUserAuthenticate = CheckUser\n  end\n" + HTTP.format(more="    AuthenticationManager = Login\n")
WRITE = ("procedure Keep;", "begin\n  Query1.Edit;\n  Query1.Post;\nend;")


@pytest.mark.parametrize("check, checked", [
    ("  valid := Ok(User);", True),
    ("  if User = '' then\n    valid := False\n  else\n    valid := True;", True),
    ("  if User = 'x' then\n    valid := True;", True),
    ("  if User = '' then raise Exception.Create('no');", True),
    ("  { TODO : Validate the client user and password. }\n  valid := True;", False),
    ("  Valid := True;\n  UserRoles.Add('admin');", False),
    ("", False),
    ("  valid := False;\n  valid := True;", False),
    ("  if User = 'x' then\n    valid := True\n  else\n    valid := True;", False),
    ("  valid := 1 = 1;", False),
    ("  valid := 1 = 2;", True),
    ("  valid := not False;", False),
    ("  valid := not True;", True),
    ("  valid := not (False and Ok(User));", False),
    ("  valid := Ok(User) or True;", False),
    ("  valid := Ok(User) and True;", True),
    ("  valid := User = User;", False),
    ("  valid := User = Password;", True),
    ("  valid := True;\n  Log(User, Password);\n  Memo1.Lines.Add(Password);\n  WriteLog(Password);", False),
    ("  valid := True;\n  Login(User, Password);", True),
    ("  valid := True;\n  Log(valid);", True),
    ("  if not Ok(User) then\n    raise Exception.Create('deny');\n  valid := True;", True),
    ("  if User = '' then\n    raise Exception.Create('deny');\n  valid := True;", True),
    ("  Check(User, Password);\n  valid := True;", True),
    ("  Check(Password, valid);", True),
    ("  valid := False;\n  if User = '' then\n    Exit;\n  valid := True;", True),
    ("  valid := True;\n  Exit;\n  valid := False;", False),
    ("  with Self do\n    valid := True;", False),
    ("  try\n    valid := True;\n  except\n    valid := False;\n  end;", True),
])
def test_a_login_check_that_accepts_everyone_is_no_check(tmp_path, check, checked):
    """The wizard writes `valid := True` and leaves the rest to the programmer."""
    analysis = _snap(tmp_path, WRITE, transport=LOGIN, check=check)
    found = flow(analysis, "GET /datasnap/rest/TOrders/Keep")
    assert found.authenticated is checked
    assert found.middleware == (["TContainer.Login.OnUserAuthenticate"] if checked else [])
    assert any("accepts everyone" in note and "Container.pas:" in note for note in analysis.scan.notes) is not checked


def test_a_login_component_that_nobody_uses_is_no_check(tmp_path):
    analysis = _snap(tmp_path, WRITE, transport=LOGIN.replace("    AuthenticationManager = Login\n", ""))
    assert flow(analysis, "GET /datasnap/rest/TOrders/Keep").authenticated is False


def test_a_login_component_set_in_code(tmp_path):
    main = "unit Setup;\ninterface\nuses DataSnap.DSHTTP, Container;\nimplementation\nprocedure Go(C: TContainer);\nbegin\n  C.Http.AuthenticationManager := C.Login;\nend;\nend.\n"
    analysis = _snap(tmp_path, WRITE, transport=LOGIN.replace("    AuthenticationManager = Login\n", ""), files={"Setup.pas": main})
    assert flow(analysis, "GET /datasnap/rest/TOrders/Keep").authenticated is True


def test_a_transport_without_a_login_is_open(tmp_path):
    transport = LOGIN + "  object Other: TDSHTTPService\n    DSContext = 'open'\n  end\n"
    found = {f.entry_name: f.authenticated for f in _snap(tmp_path, WRITE, transport=transport).flows if f.entry_kind == "http_route"}
    assert found == {"GET /datasnap/rest/TOrders/Keep": True, "GET /open/rest/TOrders/Keep": False}


@pytest.mark.parametrize("line, transport, checked", [
    ("C.Login.OnUserAuthenticate := CheckUser;", LOGIN.replace("    OnUserAuthenticate = CheckUser\n", ""), True),
    ("C.Http.AuthenticationManager := nil;", LOGIN, False),
])
def test_a_login_that_code_adds_or_takes_away(tmp_path, line, transport, checked):
    container = CONTAINER.format(value="Methods.TOrders", check="  valid := Ok(User);").replace("implementation\n", "implementation\n", 1)
    container = container.replace("    procedure CheckUser", "    procedure Setup(C: TContainer);\n    procedure CheckUser").replace(
        "end.\n", f"procedure TContainer.Setup(C: TContainer);\nbegin\n  {line}\nend;\nend.\n")
    analysis = _snap(tmp_path, WRITE, transport=transport, files={"Container.pas": container})
    assert flow(analysis, "GET /datasnap/rest/TOrders/Keep").authenticated is checked


@pytest.mark.parametrize("more, checked", [("", False), ("    AuthenticationManager = Login\n", True)])
def test_an_open_port_beside_the_checked_one(tmp_path, more, checked):
    transport = LOGIN + f"  object Tcp: TDSTCPServerTransport\n{more}  end\n"
    assert flow(_snap(tmp_path, WRITE, transport=transport), "GET /datasnap/rest/TOrders/Keep").authenticated is checked


def test_settings_inside_an_if_are_not_certain(tmp_path):
    setup = ("unit Setup;\ninterface\nuses DataSnap.DSHTTP, Container;\nimplementation\nprocedure Go(C: TContainer);\nbegin\n  if ParamStr(1) = 'x' then\n  begin\n"
             "    C.Http.AuthenticationManager := C.Login;\n    C.Http.DSContext := 'private/';\n  end;\nend;\nend.\n")
    analysis = _snap(tmp_path, WRITE, transport=LOGIN.replace("    AuthenticationManager = Login\n", ""), files={"Setup.pas": setup})
    found = {f.entry_name: f.authenticated for f in analysis.flows if f.entry_kind == "http_route"}
    assert found == {"GET /datasnap/rest/TOrders/Keep": False, "GET /private/rest/TOrders/Keep": False}


PROVIDER = "  object Provider1: TDataSetProvider\n    DataSet = Query1\n{options}  end\n"


def test_a_provider_writes_without_any_code(tmp_path):
    analysis = _snap(tmp_path / "a", base="TDSServerModule", components=PROVIDER.format(options=""))
    name = "TOrders.Provider1.ApplyUpdates"
    assert _names(analysis) == [name]
    assert risk(analysis, name) == "low_risk_write"
    assert effects(analysis, "TOrders.Provider1.ApplyUpdates") == [("db", "write", "update", "orders")]
    assert _names(_snap(tmp_path / "b", base="TDSServerModule", components=PROVIDER.format(options="    Options = [poReadOnly]\n"))) == []


def test_a_provider_that_code_opens(tmp_path):
    code = "\nprocedure TOrders.Made(Sender: TObject);\nbegin\n  Provider1.Options := [];\nend;\n"
    analysis = _snap(tmp_path, base="TDSServerModule", published="    Provider1: TDataSetProvider;\n    procedure Made(Sender: TObject);", code=code,
                     components="  OnCreate = Made\n" + PROVIDER.format(options="    Options = [poReadOnly]\n"))
    assert _names(analysis) == ["TOrders.Provider1.ApplyUpdates"]


def test_a_provider_that_takes_sql_from_the_client(tmp_path):
    for number, options in enumerate(("[poAllowCommandText]", "[poReadOnly, poAllowCommandText]")):
        analysis = _snap(tmp_path / str(number), base="TDSServerModule", components=PROVIDER.format(options=f"    Options = {options}\n"))
        assert ("db", "unknown", "", "") in effects(analysis, "TOrders.Provider1.ApplyUpdates"), options
        assert risk(analysis, "TOrders.Provider1") == "low_risk_write"


@pytest.mark.parametrize("value", ["nil", "Methods.TOrders"])
def test_a_provider_of_an_ordinary_data_module_is_not_reachable(tmp_path, value):
    assert _names(_snap(tmp_path, components=PROVIDER.format(options=""), value=value)) == []


SHARED = {
    "Shop.pas": ("unit Shop;\ninterface\nuses Classes, FireDAC.Comp.Client;\ntype\n  TShop = class(TDataModule)\n    Tables: TFDMemTable;\n    TablesFree: TBooleanField;\n"
                 "    procedure Clear;\n  end;\nvar\n  ShopDM: TShop;\nimplementation\n{$R *.dfm}\nprocedure TShop.Clear;\nbegin\n  Tables.Edit;\n  Tables.Post;\nend;\nend.\n"),
    "Shop.dfm": "object ShopDM: TShop\n  object Tables: TFDMemTable\n    object TablesFree: TBooleanField\n    end\n  end\nend\n",
}


@pytest.mark.parametrize("body, expected", [
    ("  ShopDM.Tables.Edit;\n  ShopDM.Tables.Post;", "low_risk_write"), ("  ShopDM.TablesFree.AsBoolean := True;", "low_risk_write"), ("  ShopDM.Clear;", "low_risk_write"),
    ("  ShopDM.Tables.LoadFromFile('x');", "low_risk_write"), ("  ShopDM.Tables.CopyDataSet(Query1);", "low_risk_write"), ("  ShopDM.Tables.Data := Query1.Data;", "low_risk_write"),
    ("  Query1.Data := ShopDM.Tables.Data;", "read_only"), ("  Own.Data := Query1.Data;", "read_only"),
    ("  ShopDM.Tables.First;", "read_only"), ("  Own.Edit;\n  Own.Post;", "read_only"),
])
def test_data_in_memory_is_shared_by_the_clients_of_a_server(tmp_path, body, expected):
    """Found in a real restaurant server: a GET frees a table in a TFDMemTable of another module."""
    analysis = _snap(tmp_path, ("procedure Free;", f"begin\n{body}\nend;"), uses=", Shop", published="    Own: TFDMemTable;", components="  object Own: TFDMemTable\n  end\n", files=SHARED)
    assert risk(analysis, "GET /datasnap/rest/TOrders/Free") == expected


# -- RAD Server ------------------------------------------------------------------

ARGS = "(const AContext: TEndpointContext; const ARequest: TEndpointRequest; const AResponse: TEndpointResponse)"
RESOURCE = """unit Res;
interface
uses SysUtils, Classes, DB, FireDAC.Comp.Client, EMS.Services, EMS.ResourceAPI;
const
  PATH = 'tasks';
type
{types}
  {name}
  TRes = class({base})
    Query1: TFDQuery;
{fields}
{members}
  end;
implementation
{{$R *.dfm}}
{code}
procedure Register;
begin
  RegisterResource(TypeInfo(TRes));
end;
end.
"""


def _rad(tmp_path, members="", code="", name="[ResourceName('orders')]", fields="", components="", types="", base="TDataModule", files=None):
    unit = RESOURCE.format(name=name, members=members, code=code, fields=fields, types=types, base=base)
    form = f"object Res: TRes\n  object Query1: TFDQuery\n    SQL.Strings = ('select * from orders')\n  end\n{components}end\n"
    return analyze(tmp_path, {"Res.pas": unit, "Res.dfm": form, **(files or {})})


def _endpoint(name, attributes="", body="  Query1.Open;\n  AResponse.Body.SetValue(nil, True);"):
    return f"  published\n{attributes}    procedure {name}{ARGS};\n", f"procedure TRes.{name}{ARGS};\nbegin\n{body}\nend;\n"


@pytest.mark.parametrize("method, attributes, shown", [
    ("Get", "", "GET /orders"),
    ("GetItem", "    [ResourceSuffix('{item}')]\n", "GET /orders/{item}"),
    ("Post", "    [ResourceSuffix('/')]\n", "POST /orders"),
    ("PutItem", "    [EndpointName('Change')]\n    [ResourceSuffix('/{item}')] // by id\n", "PUT /orders/{item}"),
    ("DeleteTask", "    [ResourceSuffix('./tasks')]\n", "DELETE /orders/tasks"),
    ("PostTask", "    [EndpointName('Add'), ResourceSuffix('./tasks/add')]\n", "POST /orders/tasks/add"),
    ("GetAll", "    [ResourceSuffix(PATH + '/all')]\n", "GET /orders/tasks/all"),
    ("GetAll", "    [ResourceSuffix(OtherUnit.MISSING)]\n", "GET (path not known)"),
    ("Publish", "    [EndpointMethod(TEndpointRequest.TMethod.Put)]\n", "PUT /orders"),
    ("Publish", "", "ANY /orders"),
    ("Get", "    [EndPointRequestSummary('Tests', 'List', 'Returns {a} ''list''', 'application/json', '')]\n    [EndPointResponseDetails(200, 'Ok', TAPIDoc.TPrimitiveType.spObject)]\n",
     "GET /orders"),
])
def test_the_route_of_an_endpoint(tmp_path, method, attributes, shown):
    analysis = _rad(tmp_path, *_endpoint(method, attributes))
    entry, = analysis.entry_points
    verb, _, path = shown.partition(" ")
    assert (entry.kind, entry.framework, entry.name, entry.method) == ("http_route", "radserver", shown, verb)
    assert entry.path == (path if path.startswith("/") else None)
    assert entry.handler == f"Res.pas::TRes.{method}"
    if verb == "GET":
        assert risk(analysis, shown) == "read_only"  # answering is no side effect


def test_only_what_rad_server_can_call_is_an_endpoint(tmp_path):
    members = f"    procedure Made(Sender: TObject);\n  private\n    procedure GetInner{ARGS};\n  published\n    procedure Get{ARGS};\n    procedure Helper(A: Integer);\n"
    code = f"procedure TRes.Get{ARGS};\nbegin\n  GetInner(AContext, ARequest, AResponse);\nend;\nprocedure TRes.GetInner{ARGS};\nbegin\n  Query1.Delete;\nend;\n"
    analysis = _rad(tmp_path, members, code)
    assert _names(analysis, "radserver") == ["GET /orders"]
    assert risk(analysis, "GET /orders") == "high_risk"


def test_a_resource_without_a_name_has_no_known_path(tmp_path):
    analysis = _rad(tmp_path, *_endpoint("Get"), name="")
    assert _names(analysis, "radserver") == ["GET (path not known)"]
    assert [tool.include for tool in analysis.tools] == [False]


def test_a_resource_component_alone_is_enough(tmp_path):
    analysis = _rad(tmp_path, name="", fields="    Rows: TEMSDataSetResource;", components=DATA.format(actions="    AllowedActions = [List, Delete]\n"))
    assert _names(analysis, "radserver") == ["DELETE (path not known)", "GET (path not known)"]


def test_an_endpoint_without_a_body_is_never_read_only(tmp_path):
    analysis = _rad(tmp_path, _endpoint("Get")[0])
    assert risk(analysis, "GET /orders") == "low_risk_write"


def test_endpoints_of_a_parent_class_get_the_name_of_the_resource(tmp_path):
    types = f"  TBase = class(TDataModule)\n  published\n    [ResourceSuffix('{{id}}')]\n    procedure GetItem{ARGS};\n  end;\n"
    analysis = _rad(tmp_path, types=types, base="TBase", code=f"procedure TBase.GetItem{ARGS};\nbegin\nend;\n")
    assert _names(analysis, "radserver") == ["GET /orders/{id}"]


DATA = "  object Rows: TEMSDataSetResource\n{actions}    DataSet = Query1\n  end\n"
ALL = "    AllowedActions = [List, Get, Post, Put, Delete]\n"
SUFFIXES = "    [ResourceSuffix('list', '/')]\n    [ResourceSuffix('get', '/{ID}')]\n    [ResourceSuffix('delete', '/{ID}')]\n"


def test_a_dataset_resource_writes_without_any_code(tmp_path):
    analysis = _rad(tmp_path, fields=f"{SUFFIXES}    Rows: TEMSDataSetResource;", components=DATA.format(actions="    AllowedActions = [List, Get, Delete]\n"))
    assert [(f.entry_name, f.risk) for f in analysis.flows] == [
        ("GET /orders", "read_only"), ("DELETE /orders/{ID}", "high_risk"), ("GET /orders/{ID}", "read_only"),
    ]
    assert effects(analysis, "TRes.Rows.Delete") == [("db", "write", "delete", "orders")]
    line = next(n for n, text in enumerate((tmp_path / "Res.pas").read_text().splitlines(), 1) if "Rows: TEMSDataSetResource" in text)
    assert {e.line for e in analysis.entry_points} == {line}


def test_one_suffix_for_all_actions(tmp_path):
    components = DATA.format(actions=ALL + "    KeyFields = 'A;B'\n")
    analysis = _rad(tmp_path, fields="    [ResourceSuffix('rows')]\n    Rows: TEMSDataSetResource;", components=components)
    assert _names(analysis, "radserver") == [
        "DELETE /orders/rows/{A}/{B}", "GET /orders/rows", "GET /orders/rows/{A}/{B}", "POST /orders/rows", "PUT /orders/rows/{A}/{B}",
    ]
    assert risk(analysis, "POST /orders/rows") == risk(analysis, "PUT /orders/rows") == "low_risk_write"


@pytest.mark.parametrize("fields, actions, expected", [
    ("    Rows: TEMSDataSetResource;", ALL.replace("List, Get, Post, Put, ", ""), [("DELETE (path not known)", "high_risk")]),
    ("    Rows: TEMSDataSetResource;", "", [("ANY (path not known)", "low_risk_write")]),
    (f"{SUFFIXES}    Rows: TEMSDataSetResource;".replace("    [ResourceSuffix('delete', '/{ID}')]\n", ""), "", [("GET /orders", "read_only"), ("GET /orders/{ID}", "read_only")]),
])
def test_what_a_dataset_resource_does_not_say(tmp_path, fields, actions, expected):
    analysis = _rad(tmp_path, fields=fields, components=DATA.format(actions=actions))
    assert [(f.entry_name, f.risk) for f in analysis.flows] == expected


@pytest.mark.parametrize("value, expected", [("[TAction.Delete]", "DELETE /orders/{ID}"), ("FromFile", "ANY (path not known)"),
    ("[TAction.Delete..TAction.Delete]", "DELETE /orders/{ID}"), ("[First..Last]", "ANY (path not known)")])
def test_actions_that_code_allows(tmp_path, value, expected):
    code = f"procedure TRes.Made(Sender: TObject);\nbegin\n  Rows.AllowedActions := {value};\nend;\n"
    analysis = _rad(tmp_path, "    procedure Made(Sender: TObject);", code, fields=f"{SUFFIXES}    Rows: TEMSDataSetResource;", components=DATA.format(actions="    AllowedActions = [List]\n"))
    assert _names(analysis, "radserver") == sorted(["GET /orders", expected])


def test_a_range_of_actions(tmp_path):
    code = "procedure TRes.Made(Sender: TObject);\nbegin\n  Rows.AllowedActions := [TAction.List..TAction.Delete];\nend;\n"
    analysis = _rad(tmp_path, "    procedure Made(Sender: TObject);", code, fields="    [ResourceSuffix('rows')]\n    Rows: TEMSDataSetResource;", components=DATA.format(actions="    AllowedActions = [List]\n"))
    assert sorted({e.method for e in analysis.entry_points if e.framework == "radserver"}) == ["DELETE", "GET", "POST", "PUT"]


@pytest.mark.parametrize("unit, line", [("Res", "with Rows do\n    AllowedActions := [Delete];"), ("Setup", "R.Rows.AllowedActions := [TAction.Delete];"), ("Setup", "with R.Rows do\n    AllowedActions := [Delete];")])
def test_actions_set_with_another_spelling_or_in_another_unit(tmp_path, unit, line):
    setup = f"unit Setup;\ninterface\nuses Res;\nimplementation\nprocedure Go(R: TRes);\nbegin\n  {line}\nend;\nend.\n"
    own = f"procedure Go;\nbegin\n  {line}\nend;\n"
    analysis = _rad(tmp_path, code=own if unit == "Res" else "", fields=f"{SUFFIXES}    Rows: TEMSDataSetResource;",
                    components=DATA.format(actions="    AllowedActions = [List]\n"), files={"Setup.pas": setup} if unit == "Setup" else None)
    assert _names(analysis, "radserver") == ["DELETE /orders/{ID}", "GET /orders"]


def test_a_child_form_changes_a_component_and_keeps_its_suffix(tmp_path):
    base = "unit Base;\ninterface\nuses EMS.ResourceAPI, FireDAC.Comp.Client;\ntype\n  TBase = class(TDataModule)\n    [ResourceSuffix('rows')]\n    Rows: TEMSDataSetResource;\n  end;\nimplementation\n{$R *.dfm}\nend.\n"
    res = "unit Res;\ninterface\nuses EMS.ResourceAPI, Base;\ntype\n  [ResourceName('orders')]\n  TRes = class(TBase)\n  end;\nimplementation\n{$R *.dfm}\nend.\n"
    analysis = analyze(tmp_path, {
        "Base.pas": base, "Base.dfm": "object BaseModule: TBase\n  object Rows: TEMSDataSetResource\n    AllowedActions = [List]\n  end\nend\n",
        "Res.pas": res, "Res.dfm": "inherited Res: TRes\n  inherited Rows: TEMSDataSetResource\n    AllowedActions = [Delete]\n  end\nend\n",
    })
    assert _names(analysis, "radserver") == ["DELETE /orders/rows/{id}"]


@pytest.mark.parametrize("line", ["AContext.Users.DeleteUser('bob');", "ARequest.DeleteAccount();", "AContext.UnknownWrite;"])
def test_an_unknown_call_on_what_the_server_gives_is_reported(tmp_path, line):
    analysis = _rad(tmp_path, *_endpoint("Get", body=f"  {line}"))
    assert risk(analysis, "GET /orders") == "low_risk_write"


@pytest.mark.parametrize("line", ["AContext.Response.RaiseUnauthorized('no');", "if AContext.Request.Params.Count = 0 then Exit;", "AResponse.RaiseNotFound('no');", "AResponse.StatusCode := 404;", "AResponse.Body.SetValue(nil, True);", "S := ARequest.Params.Values['id'];"])
def test_an_ordinary_answer_is_not_a_write(tmp_path, line):
    analysis = _rad(tmp_path, *_endpoint("Get", body=f"  {line}"))
    assert risk(analysis, "GET /orders") == "read_only"


def test_a_constant_of_a_named_unit(tmp_path):
    other = "unit Other;\ninterface\nconst\n  PATH = 'other';\nimplementation\nend.\n"
    for number, (uses, expected) in enumerate([("EMS.ResourceAPI, Other;", "GET /orders/other"), ("EMS.ResourceAPI;", "GET (path not known)")]):
        root = tmp_path / str(number)
        _rad(root, *_endpoint("Get", "    [ResourceSuffix(Other.PATH)]\n"), files={"Other.pas": other})
        (root / "Res.pas").write_text((root / "Res.pas").read_text().replace("EMS.ResourceAPI;", uses))
        assert _names(analyze(root, {}), "radserver") == [expected]


def test_both_names_of_a_condition(tmp_path):
    analysis = _rad(tmp_path, *_endpoint("Get"), name="{$IFDEF A}\n  [ResourceName('a')]\n  {$ELSE}\n  [ResourceName('b')]\n  {$ENDIF}")
    assert _names(analysis, "radserver") == ["GET /a", "GET /b"]
    assert not [note for note in analysis.scan.notes if "side effects" in note]  # `RegisterResource` is not one


@pytest.mark.parametrize("value", ["PATH + PATH + PATH", "PATH + PATH + PATH + PATH + PATH + PATH", "B + B"])
def test_a_constant_that_needs_itself_is_quick(tmp_path, value):
    unit = f"unit Res;\ninterface\nuses EMS.ResourceAPI;\nconst\n  PATH = {value};\n  B = PATH + PATH;\ntype\n  [ResourceName(PATH)]\n  TRes = class\n  published\n    procedure Get{ARGS};\n  end;\nimplementation\nend.\n"
    start = time.perf_counter()
    assert _names(analyze(tmp_path, {"Res.pas": unit}), "radserver") == ["GET (path not known)"]
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("code", ["RegisterResource(42);", "R.DeleteAccount();"])
def test_programs_that_are_no_server_keep_what_they_reported(tmp_path, code):
    analysis = analyze(tmp_path, {"A.dpr": f"program A;\nuses Vendor;\nvar R: TEndpointContext;\nbegin\n  {code}\nend.\n"})
    assert [f.risk for f in analysis.flows] == ["low_risk_write"]


def test_many_resources_are_quick(tmp_path):
    fields = "".join(f"    F{n}: TEMSFileResource;\n" for n in range(1500))
    start = time.perf_counter()
    analysis = analyze(tmp_path, {"Res.pas": f"unit Res;\ninterface\nuses EMS.ResourceAPI;\ntype\n  [ResourceName('r')]\n  TRes = class\n{fields}  end;\nimplementation\nend.\n"})
    assert len(analysis.entry_points) == 1500
    assert time.perf_counter() - start < 15


def test_a_file_resource(tmp_path):
    components = "  object Docs: TEMSFileResource\n    AllowedActions = [Get, Put, Delete]\n    PathTemplate = 'c:\\docs\\{id}'\n  end\n"
    analysis = _rad(tmp_path, fields="    [ResourceSuffix('docs')]\n    Docs: TEMSFileResource;", components=components)
    assert [(f.entry_name, f.risk, [(r.kind, r.op) if hasattr(r, "kind") else (r.resource, r.op) for r in f.resources]) for f in analysis.flows] == [
        ("DELETE /orders/docs/{id}", "high_risk", [("file", "write")]),
        ("GET /orders/docs/{id}", "read_only", [("file", "read")]),
        ("PUT /orders/docs/{id}", "low_risk_write", [("file", "write")]),
    ]
    assert "c:" not in str(analysis.to_dict()).lower()


# -- both, and input that is not what it should be -----------------------------------


def test_no_check_is_reported_on_a_write(tmp_path):
    analysis = _rad(tmp_path, *_endpoint("Post", body="  Query1.Edit;\n  Query1.Post;"))
    assert any("no authentication" in r.text for r in flow(analysis, "POST /orders").reasons)
    assert reasons(analysis, "POST /orders")


@pytest.mark.parametrize("attribute, names", [
    ("[ResourceName('a'), Other]", ["resourcename", "other"]), ("[ResourceNameAttribute('a')]", ["resourcename"]), ("[EMS.ResourceTypes.ResourceName('a')]", ["resourcename"]),
    ("[]", []), ("[,]", []), ("['{0-1}']", []), ("[1]", []), ("[A(1, 2), B((3))]", ["a", "b"]),
])
def test_attributes(attribute, names):
    file = parse(f"unit U;\ninterface\ntype\n  {attribute}\n  TA = class\n    X: Integer;\n  end;\n  TB = class\n  end;\nimplementation\nend.\n")
    assert [[a.name for a in cls.attributes] for cls in file.classes] == [names, []]
    assert [cls.fields for cls in file.classes] == [{"x": "integer"}, {}]


def test_attributes_of_members_stay_with_their_member():
    file = parse("""program P;
type
  TA = class
  private
    [Weak] FOne: TObject;
    FTwo, FThree: TObject;
  published
    [A(1)]
    [B]
    procedure One; virtual;
    [C]
    class function Two: Integer; static;
    procedure Three;
    [D] property Four: Integer read GetFour;
    procedure Five;
  end;
begin
end.
""")
    cls, = file.classes
    assert file.errors == []
    assert {name: [a.name for a in marks] for name, marks in cls.marks.items()} == {"fone": ["weak"]}
    assert {m.name: [a.name for a in m.attributes] for m in cls.methods} == {"One": ["a", "b"], "Two": ["c"], "Three": [], "Five": []}
    assert cls.places == {"fone": 5, "ftwo": 6, "fthree": 6}


@pytest.mark.parametrize("text", [
    "[ResourceName(", "[A(]", "[" * 3000, "[A(" * 2000, "[ResourceName('a')" * 500, "[ResourceName('a')]" * 5000, "[A]" * 20000,
])
def test_hostile_attributes_are_quick(tmp_path, text):
    start = time.perf_counter()
    analyze(tmp_path, {"Res.pas": f"unit Res;\ninterface\nuses EMS.ResourceAPI;\ntype\n  {text}\n  TRes = class(TDataModule)\n  published\n    procedure Get{ARGS};\n  end;\nimplementation\nend.\n"})
    assert time.perf_counter() - start < 20


def test_classes_that_inherit_from_each_other_do_not_hang(tmp_path):
    unit = ("unit Loop;\ninterface\nuses DataSnap.DSServer;\ntype\n  TA = class(TB)\n  public\n    procedure One;\n  end;\n  TB = class(TA)\n  public\n    procedure Two;\n  end;\n"
            "implementation\nprocedure P;\nbegin\n  PersistentClass := TA;\nend;\nend.\n")
    assert _names(analyze(tmp_path, {"Loop.pas": unit})) == ["TA.One", "TA.Two"]


def test_text_from_the_source_stays_data(tmp_path):
    analysis = _rad(tmp_path, *_endpoint("Get", "    [ResourceSuffix('<script>x</script>')]\n"))
    assert [tool.include for tool in analysis.tools] == [False]  # a `<` in a path is never offered
