package io.github.kevinwan26.thinksmartlightmanager;

import android.app.Activity;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.ViewGroup;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

public final class MainActivity extends Activity {
    private static final String ORIGIN = "http://127.0.0.1:18727/";
    private WebView web;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(18, 75, 184));
        getWindow().setNavigationBarColor(Color.rgb(21, 35, 59));
        showPairing();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void showPairing() {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(24), dp(20), dp(24), dp(18));
        panel.setGravity(Gravity.CENTER_VERTICAL);
        panel.setBackgroundColor(Color.rgb(244, 246, 249));
        panel.setFitsSystemWindows(true);
        TextView title = new TextView(this);
        title.setText("ThinkSmart 灯带管理");
        title.setTextSize(24);
        panel.addView(title);
        TextView instructions = new TextView(this);
        instructions.setText("在 Ubuntu 打开 Android 配对入口，完成 ADB 转发后，输入桌面小窗显示的配对码。");
        instructions.setTextSize(16);
        instructions.setPadding(0, dp(8), 0, dp(8));
        panel.addView(instructions);
        EditText token = new EditText(this);
        token.setHint("配对码");
        token.setSingleLine();
        token.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        panel.addView(token);
        Button connect = new Button(this);
        connect.setText("连接 Ubuntu");
        panel.addView(connect);
        connect.setOnClickListener(v -> {
            String value = token.getText().toString().trim();
            if (!value.matches("[A-Za-z0-9_-]{32}")) {
                token.setError("配对码为 32 位");
                return;
            }
            showControls(value);
        });
        setContentView(panel);
    }

    private void showControls(String token) {
        web = new WebView(this);
        web.setFitsSystemWindows(true);
        WebSettings settings = web.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                return !("http".equals(uri.getScheme()) && "127.0.0.1".equals(uri.getHost())
                        && uri.getPort() == 18727 && "/".equals(uri.getPath()));
            }
        });
        Button reconnect = new Button(this);
        reconnect.setText("重新配对");
        reconnect.setOnClickListener(v -> disconnect());
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setFitsSystemWindows(true);
        panel.addView(web, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        panel.addView(reconnect);
        setContentView(panel);
        web.loadUrl(ORIGIN + "#" + token);
    }

    private void disconnect() {
        releaseWebView();
        showPairing();
    }

    private void releaseWebView() {
        if (web != null) {
            ((ViewGroup) web.getParent()).removeView(web);
            web.destroy();
            web = null;
        }
    }

    @Override public void onBackPressed() {
        if (web != null) disconnect();
        else super.onBackPressed();
    }

    @Override protected void onDestroy() {
        releaseWebView();
        super.onDestroy();
    }
}
