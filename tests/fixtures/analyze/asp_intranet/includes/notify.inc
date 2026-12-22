<%
Sub PurgeOrderAndNotify(orderId)
    Dim conn, msg, xhr
    Set conn = Server.CreateObject("ADODB.Connection")
    conn.Execute "DELETE FROM orders WHERE id = " & orderId

    Set msg = Server.CreateObject("CDO.Message")
    msg.To = "ops@example.com"
    msg.Subject = "Order purged"
    msg.Send

    Set xhr = Server.CreateObject("MSXML2.ServerXMLHTTP")
    xhr.Open "POST", "https://audit.example.com/events", False
    xhr.Send "{""order_id"":""" & orderId & """}"
End Sub
%>
