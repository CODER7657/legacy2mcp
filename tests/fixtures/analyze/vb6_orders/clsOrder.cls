VERSION 1.0 CLASS
BEGIN
  MultiUse = -1
END
Attribute VB_Name = "clsOrder"
Option Explicit

Public Sub ClearVoids()
    Dim db As ADODB.Connection
    Set db = Store
    db.Execute "DELETE FROM Payments WHERE Voided = True"
End Sub
