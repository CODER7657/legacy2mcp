Attribute VB_Name = "modMain"
Option Explicit

Public Store As ADODB.Connection
Private Declare Sub StartLedger Lib "OrchardDesk.dll" ()

Public Sub Main()
    StartLedger
    Set Store = New ADODB.Connection
    Store.Open "Provider=Microsoft.Jet.OLEDB.4.0;Data Source=Orchard.mdb"
    frmOrder.Show
End Sub
