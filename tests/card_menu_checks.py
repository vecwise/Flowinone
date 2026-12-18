"""Shared desktop checks for the item menu, including dynamically loaded cards."""


def check_card_menu(page, card):
    from playwright.sync_api import expect

    menu = card.locator('.gallery-card-more')
    button = menu.locator('summary')
    panel = menu.locator('.gallery-card-more-actions')
    button.scroll_into_view_if_needed()
    card.hover(position={'x': 12, 'y': 12})
    button.hover()
    before = button.bounding_box()
    button.click()
    expect(panel).to_be_visible()
    after = button.bounding_box()
    panel.click(position={'x': 3, 'y': 3})
    expect(panel).to_be_visible()
    page.mouse.click(4, page.viewport_size['height'] // 2)
    assert after == before, (before, after)
    assert not menu.evaluate('menu => menu.open')
    button.press('Enter')
    expect(panel).to_be_visible()
    page.keyboard.press('Escape')
    expect(panel).to_be_hidden()
    expect(button).to_be_focused()


def check_outside_clicks(page, card):
    from playwright.sync_api import expect

    panel = card.locator('.gallery-card-more-actions')
    for button in ('left', 'right'):
        card.hover()
        card.locator('.gallery-card-more summary').click()
        expect(panel).to_be_visible()
        page.mouse.click(4, page.viewport_size['height'] // 2, button=button)
        expect(panel).to_be_hidden(timeout=1000)
