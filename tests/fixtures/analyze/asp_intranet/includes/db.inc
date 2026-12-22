<%
Function OpenDb()
    Dim conn
    Set conn = Server.CreateObject("ADODB.Connection")
    Set OpenDb = conn
End Function
%>
