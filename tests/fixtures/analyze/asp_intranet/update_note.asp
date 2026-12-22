<!-- #include file="includes/db.inc" -->
<%
Dim orderId, note, conn
orderId = Request.Form("order_id")
note = Request.Form("note")
Set conn = Server.CreateObject("ADODB.Connection")
conn.Execute "UPDATE orders SET note = '" & note & "' WHERE id = " & orderId
%>
