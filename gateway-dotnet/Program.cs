// FinPilot API gateway: authentication, role-based authorization and a thin proxy to the AI service.
// The AI service never trusts the browser; it only sees the user and tenant this gateway puts in X-User and X-Tenant.
using System.IdentityModel.Tokens.Jwt;
using System.Security.Claims;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Authentication.JwtBearer;
using Microsoft.IdentityModel.Tokens;

var builder = WebApplication.CreateBuilder(args);
var cfg = builder.Configuration;
var port = Environment.GetEnvironmentVariable("PORT") ?? "8080";
builder.WebHost.UseUrls($"http://0.0.0.0:{port}");
// Fail closed: refuse to start with a weak key, and never with the sample key outside Development.
var jwtKey = cfg["Jwt:Key"] ?? "";
if (jwtKey.Length < 32)
    throw new InvalidOperationException("Jwt:Key must be at least 32 characters. Set it via environment variable or Key Vault.");
if (!builder.Environment.IsDevelopment() && jwtKey.StartsWith("change-this", StringComparison.OrdinalIgnoreCase))
    throw new InvalidOperationException("Jwt:Key still has the sample value. Set a real secret before running outside Development.");
var aiApiKey = cfg["AiService:ApiKey"];
var key = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(jwtKey));
const string Issuer = "finpilot-gateway";
string[] allowedRoles = { "viewer", "analyst", "approver" };
var tenantRule = new Regex(@"^[A-Za-z0-9_-]{1,40}\z");   // must match the AI service's validate_tenant()

builder.Services.AddAuthentication(JwtBearerDefaults.AuthenticationScheme).AddJwtBearer(o =>
{
    o.TokenValidationParameters = new TokenValidationParameters
    {
        ValidIssuer = Issuer, ValidateIssuer = true, ValidateAudience = false,
        IssuerSigningKey = key, ValidateIssuerSigningKey = true, ValidateLifetime = true,
        NameClaimType = "name", RoleClaimType = "role",
    };
});
builder.Services.AddAuthorization();
builder.Services.AddHttpClient("ai", c =>
{
    c.BaseAddress = new Uri(cfg["AiService:BaseUrl"] ?? "http://localhost:8000");
    c.Timeout = TimeSpan.FromMinutes(5); // local models can be slow on CPU
});
var corsOrigins = (cfg["Cors:Origins"] ?? "http://localhost:5173")
    .Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
builder.Services.AddCors(o => o.AddDefaultPolicy(p => p.WithOrigins(corsOrigins).AllowAnyHeader().AllowAnyMethod()));

var app = builder.Build();
app.UseCors();
app.UseAuthentication();
app.UseAuthorization();

// DEV ONLY: hands out a token for a demo user. Replace with Entra ID / your identity provider in production.
if (app.Environment.IsDevelopment())
{
    app.MapPost("/auth/dev-token", (DevLogin login) =>
    {
        if (string.IsNullOrWhiteSpace(login.User) || !allowedRoles.Contains(login.Role))
            return Results.BadRequest(new { error = "user is required and role must be viewer, analyst or approver" });
        var tenant = string.IsNullOrWhiteSpace(login.Tenant) ? "default" : login.Tenant;
        if (!tenantRule.IsMatch(tenant))
            return Results.BadRequest(new { error = "tenant may only contain letters, numbers, - and _ (max 40)" });
        var token = new JwtSecurityToken(Issuer, null,
            new[] { new Claim("name", login.User), new Claim("role", login.Role), new Claim("tenant", tenant) },
            expires: DateTime.UtcNow.AddHours(8),
            signingCredentials: new SigningCredentials(key, SecurityAlgorithms.HmacSha256));
        return Results.Ok(new { token = new JwtSecurityTokenHandler().WriteToken(token) });
    });
}

var decision = new Regex(@"^approvals/\d+/(approve|reject)$", RegexOptions.IgnoreCase);

app.Map("/api/{**path}", async (HttpContext ctx, string path, IHttpClientFactory factory) =>
{
    // Only users with the 'approver' role may approve or reject agent proposals.
    if (decision.IsMatch(path) && !ctx.User.IsInRole("approver"))
        return Results.StatusCode(StatusCodes.Status403Forbidden);

    // The tenant also comes from the verified token. A missing or malformed claim is refused, never defaulted.
    var tenantClaim = ctx.User.FindFirst("tenant")?.Value;
    if (tenantClaim is null || !tenantRule.IsMatch(tenantClaim))
        return Results.Json(new { error = "token has no valid tenant claim" }, statusCode: StatusCodes.Status403Forbidden);

    var upstream = new HttpRequestMessage(new HttpMethod(ctx.Request.Method), $"/{path}{ctx.Request.QueryString}");
    upstream.Headers.Add("X-User", ctx.User.Identity?.Name ?? "unknown");   // identity comes from the verified JWT, never from the browser
    upstream.Headers.Add("X-Tenant", tenantClaim);                          // data separation: the AI service scopes every query to this
    if (!string.IsNullOrEmpty(aiApiKey)) upstream.Headers.Add("X-Api-Key", aiApiKey);  // proves to the AI service that this is the gateway
    if (ctx.Request.ContentLength > 0 || ctx.Request.Headers.ContainsKey("Transfer-Encoding"))
    {
        upstream.Content = new StreamContent(ctx.Request.Body);
        if (ctx.Request.ContentType is not null)
            upstream.Content.Headers.TryAddWithoutValidation("Content-Type", ctx.Request.ContentType);
    }

    var response = await factory.CreateClient("ai").SendAsync(upstream, HttpCompletionOption.ResponseHeadersRead, ctx.RequestAborted);
    ctx.Response.StatusCode = (int)response.StatusCode;
    ctx.Response.ContentType = response.Content.Headers.ContentType?.ToString();
    await response.Content.CopyToAsync(ctx.Response.Body, ctx.RequestAborted);
    return Results.Empty;
}).RequireAuthorization();

app.MapGet("/health", () => Results.Ok(new { status = "ok" }));
app.Run();

record DevLogin(string User, string Role, string? Tenant = null);
