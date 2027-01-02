object ServerMethods1: TServerMethods1
  OnCreate = DSServerModuleCreate
  Height = 300
  Width = 400
  object Connection: TFDConnection
    Params.Strings = (
      'DriverID=PG')
    LoginPrompt = False
  end
  object OrdersQuery: TFDQuery
    Connection = Connection
    SQL.Strings = (
      'SELECT id, customer_id, total'
      'FROM orders')
  end
  object WorkQuery: TFDQuery
    Connection = Connection
  end
  object OrdersProvider: TDataSetProvider
    DataSet = OrdersQuery
  end
end
