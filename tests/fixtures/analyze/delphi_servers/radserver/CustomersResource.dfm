object CustomersResource: TCustomersResource
  Height = 300
  Width = 400
  object Connection: TFDConnection
    Params.Strings = (
      'DriverID=PG')
    LoginPrompt = False
  end
  object CustomersQuery: TFDQuery
    Connection = Connection
    SQL.Strings = (
      'SELECT id, name'
      'FROM customers')
  end
  object Customers: TEMSDataSetResource
    AllowedActions = [List, Get, Put, Delete]
    DataSet = CustomersQuery
    KeyFields = 'id'
  end
  object Photos: TEMSFileResource
    AllowedActions = [Get]
    PathTemplate = 'photos\{file}'
  end
end
