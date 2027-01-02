unit CustomersResource;

interface

uses
  System.SysUtils, System.Classes, System.JSON, Data.DB, EMS.Services, EMS.ResourceAPI, EMS.ResourceTypes,
  EMS.DataSetResource, EMS.FileResource, FireDAC.Comp.Client;

type
  [ResourceName('customers')]
  TCustomersResource = class(TDataModule)
    Connection: TFDConnection;
    CustomersQuery: TFDQuery;
    [ResourceSuffix('list', '/')]
    [ResourceSuffix('get', '/{id}')]
    [ResourceSuffix('put', '/{id}')]
    [ResourceSuffix('delete', '/{id}')]
    Customers: TEMSDataSetResource;
    [ResourceSuffix('get', '/photos/{file}')]
    Photos: TEMSFileResource;
  published
    [EndpointName('Search')]
    [ResourceSuffix('./search/{name}')]
    procedure GetSearch(const AContext: TEndpointContext; const ARequest: TEndpointRequest; const AResponse: TEndpointResponse);
    [ResourceSuffix('./{id}/block')]
    procedure PostBlock(const AContext: TEndpointContext; const ARequest: TEndpointRequest; const AResponse: TEndpointResponse);
  end;

implementation

{$R *.dfm}

procedure TCustomersResource.GetSearch(const AContext: TEndpointContext; const ARequest: TEndpointRequest;
  const AResponse: TEndpointResponse);
begin
  CustomersQuery.Open;
  AResponse.Body.SetValue(TJSONString.Create(CustomersQuery.FieldByName('name').AsString), True);
end;

procedure TCustomersResource.PostBlock(const AContext: TEndpointContext; const ARequest: TEndpointRequest;
  const AResponse: TEndpointResponse);
begin
  Connection.ExecSQL('UPDATE customers SET blocked = 1 WHERE id = :id', [ARequest.Params.Values['id']]);
end;

procedure Register;
begin
  RegisterResource(TypeInfo(TCustomersResource));
end;

initialization
  Register;
end.
