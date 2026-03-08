import logging
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

logger = logging.getLogger(__name__)


async def accept_cookies(page):
    """Accept cookie consent banner if present"""
    selectors = [
        "#onetrust-accept-btn-handler",
        'button:has-text("Accept")'
    ]

    try:
        await page.wait_for_load_state("domcontentloaded")
    except PlaywrightTimeoutError:
        logger.debug("Timeout waiting for DOM content loaded")
    except Exception as e:
        logger.warning(f"Error waiting for DOM content loaded: {e}")

    for selector in selectors:
        try:
            await page.wait_for_selector(selector, timeout=4000)
            await page.click(selector)
            logger.info("Cookies accepted (main page)")
            return
        except PlaywrightTimeoutError:
            # Timeout is expected if selector not found
            pass
        except Exception as e:
            logger.warning(f"Error accepting cookies with selector '{selector}': {e}")

        for frame in page.frames:
            try:
                await frame.wait_for_selector(selector, timeout=2000)
                await frame.click(selector)
                logger.info("Cookies accepted (iframe)")
                return
            except PlaywrightTimeoutError:
                # Timeout is expected if selector not found in frame
                pass
            except Exception as e:
                logger.warning(f"Error accepting cookies in iframe with selector '{selector}': {e}")

    logger.debug("Cookie banner not found or already accepted")
