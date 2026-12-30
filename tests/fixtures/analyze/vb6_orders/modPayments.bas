Attribute VB_Name = "modPayments"
Option Explicit

Public Sub ReconcilePayments()
    Dim batch As New clsOrder
    batch.ClearVoids
End Sub

Public Sub RefreshLedger(ByVal ledger As Access.Application)
    Dim DoCmd As Access.DoCmd
    Set DoCmd = ledger.DoCmd
    DoCmd.OpenQuery "qryOrchardBalances"
End Sub
