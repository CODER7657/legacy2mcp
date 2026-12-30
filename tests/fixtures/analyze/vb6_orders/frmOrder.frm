VERSION 5.00
Begin VB.Form frmOrder
   Caption         =   "Orchard orders"
   ClientHeight    =   3120
   ClientWidth     =   4200
   Begin VB.ListBox lstOrders
      Height          =   2010
      Left            =   240
      Top             =   240
      Width           =   3720
   End
   Begin VB.CommandButton cmdSave
      Caption         =   "Mark packed"
      Height          =   420
      Left            =   240
      Top             =   2460
      Width           =   1680
   End
End
Attribute VB_Name = "frmOrder"
Attribute VB_PredeclaredId = True
Option Explicit

Private Sub Form_Load()
    Dim db As ADODB.Connection
    Dim rs As ADODB.Recordset
    Set db = Store
    Set rs = db.Execute("SELECT OrderID, BatchName FROM Orders WHERE Packed = 0")
    Do Until rs.EOF
        lstOrders.AddItem rs!BatchName
        lstOrders.ItemData(lstOrders.NewIndex) = rs!OrderID
        rs.MoveNext
    Loop
    rs.Close
End Sub

Private Sub cmdSave_Click()
    Dim rs As New ADODB.Recordset
    If lstOrders.ListIndex < 0 Then Exit Sub
    rs.Open "SELECT OrderID, Packed FROM Orders", Store, adOpenKeyset, adLockOptimistic
    rs.Find "OrderID = " & lstOrders.ItemData(lstOrders.ListIndex)
    If rs.EOF Then Exit Sub
    rs!Packed = True
    rs.Update
    rs.Close
End Sub

Private Sub lstOrders_Click()
    Me.Caption = lstOrders.Text
End Sub
