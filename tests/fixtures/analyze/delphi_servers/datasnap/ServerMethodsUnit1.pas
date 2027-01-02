unit ServerMethodsUnit1;

interface

uses
  System.SysUtils, System.Classes, System.JSON, Data.DB, Datasnap.DSServer, Datasnap.DSProviderDataModuleAdapter,
  Datasnap.Provider, FireDAC.Comp.Client;

type
  TServerMethods1 = class(TDSServerModule)
    Connection: TFDConnection;
    OrdersQuery: TFDQuery;
    WorkQuery: TFDQuery;
    OrdersProvider: TDataSetProvider;
    procedure DSServerModuleCreate(Sender: TObject);
  private
    procedure Run(const Sql: string);
  public
    function GetOrder(Id: Integer): string;
    procedure updateOrder(Order: TJSONObject);
    procedure cancelOrder(Id: Integer);
    procedure ImportOrders(Data: TStream);
  end;

implementation

{$R *.dfm}

procedure TServerMethods1.DSServerModuleCreate(Sender: TObject);
begin
  Connection.Connected := True;
end;

procedure TServerMethods1.Run(const Sql: string);
begin
  WorkQuery.SQL.Text := Sql;
  WorkQuery.ExecSQL;
end;

function TServerMethods1.GetOrder(Id: Integer): string;
begin
  OrdersQuery.Open;
  Result := OrdersQuery.FieldByName('total').AsString;
end;

procedure TServerMethods1.updateOrder(Order: TJSONObject);
begin
  Run('INSERT INTO orders (customer_id) VALUES (' + Order.GetValue('customer').Value + ')');
end;

procedure TServerMethods1.cancelOrder(Id: Integer);
begin
  Run('DELETE FROM orders WHERE id = ' + IntToStr(Id));
end;

procedure TServerMethods1.ImportOrders(Data: TStream);
var
  Copy: TFileStream;
begin
  Copy := TFileStream.Create('import.tmp', fmCreate);
  try
    Copy.CopyFrom(Data, 0);
  finally
    Copy.Free;
  end;
end;

end.
