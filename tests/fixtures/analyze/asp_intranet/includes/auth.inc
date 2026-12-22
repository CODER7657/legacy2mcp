<%
Sub RequireAuth()
    If IsEmpty(Session("user_id")) Then
        Response.Redirect "/login.asp"
    End If
End Sub
%>
