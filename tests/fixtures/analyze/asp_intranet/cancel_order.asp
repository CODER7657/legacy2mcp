<!-- #include file="includes/auth.inc" -->
<!-- #include file="includes/notify.inc" -->
<%
RequireAuth

Dim orderId
orderId = Request.Form("order_id")
Call PurgeOrderAndNotify(orderId)
%>
