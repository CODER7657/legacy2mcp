<!-- #include file="includes/auth.inc" -->
<!-- #include file="includes/db.inc" -->
<%
RequireAuth

Dim status, conn, rs
status = Request.QueryString("status")
Set conn = Server.CreateObject("ADODB.Connection")
Set rs = conn.Execute("SELECT id, total FROM orders WHERE status = '" & status & "'")
%>
<html><body>Orders</body></html>
